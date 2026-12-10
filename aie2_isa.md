# 第 1 章：概述与阅读约定

AMD AIE2（AI Engine-ML，`__AIE_ARCH__ = 20`，在 Ryzen AI 中称 XDNA1 NPU）的 Compute Tile 是一颗顺序发射、流水线完全暴露的 VLIW 处理器。每个指令包长 16～128 bit，最多 6 个槽并行执行。它没有数据 Cache、乱序执行和寄存器互锁，硬件资源主要用于 2D 矩阵乘累加阵列（256 INT8 MAC/拍）、面向 4 个单端口逻辑 Bank 的三端口 SRAM 通路（无 Bank 冲突时每拍峰值 64 B 读加 32 B 写）和 20-bit 三维地址生成器（AGU）。指令的时序由编译器静态安排。

![AIE2 Compute Tile 程序员视图](pic/aie2-arch-overview.png)

## 1.1 范围与依据

本手册描述 AIE2 Compute Tile 的机器指令集，包括程序员可见寄存器、存储器模型、VLIW 指令包格式、各槽的逐位编码、指令语义伪代码，以及暴露流水线的延迟与资源约束。

内容依据以下来源整理：

1. AMD 公开文档：AIE-ML 架构手册 [AM020](https://docs.amd.com/r/en-US/am020-versal-aie-ml) v1.5、Intrinsics 手册 [UG1583](https://download.amd.com/docnav/aiengine/xilinx2026_2/aiengine_ml_intrinsics/intrinsics/index.html)（2026.2）、寄存器参考手册 [AM025](https://docs.amd.com/r/en-US/am025-versal-aie-ml-register-reference) 与浮点计算应用笔记 [XAPP1406](https://docs.amd.com/r/en-US/xapp1406-aie-ml-fp-computation)。
2. 工具链：开源 [Xilinx/llvm-aie](https://github.com/Xilinx/llvm-aie)（Peano Clang 22，提交 `4f5df13df819`）与 [Xilinx/mlir-aie](https://github.com/Xilinx/mlir-aie) v1.4.5。
3. 实机：AMD Ryzen 7 8845HS（XDNA1，PCI `1022:1502`，固件 `1.5.5.391`，4×4 Compute Tile 阵列）。

AIE2 的上一代是 AIE1，后一代是 XDNA2 使用的 AIE2P（`__AIE_ARCH__ = 21`）。本手册只讨论 AIE2。

## 1.2 架构特点

与 x86、Arm、RISC-V 等通用处理器相比，AIE2 的编程模型有五点主要不同。

1. **变长 VLIW。** 取指单元每拍从 16 KB 程序存储器取一个指令包，由包的最低若干位判定长度（16、32、48、64、80、96、112 或 128 bit），再分发到 `ldb`、`lda`、`st`、`alu`、`mv`、`vec` 六个槽。`alu` 与 `mv` 也可合并为 42-bit 的 `lng` 槽。
2. **流水线暴露。** 硬件不检测寄存器相关。例如 `vlda` 延迟 7 拍，写回前读目的寄存器只能得到旧值，发射间距由编译器保证。硬件只在三种情况下停顿：锁请求阻塞（`acq`）；阻塞型流端口为空或满（AXI-Stream 的 `SS`/`MS`，Cascade 的 `SCD`/`MCD`）；多个请求同拍访问同一个单端口逻辑 Bank（128-bit 访存则为同一 512×128-bit 物理子 Bank），此时轮转仲裁，其余请求停一拍（[AM020](https://docs.amd.com/r/en-US/am020-versal-aie-ml) 第 26 页）。
3. **5 个分支延迟槽。** 控制转移指令（`j`、`jl`、`jz`、`jnz`、`jnzd`、`ret lr`）没有分支预测。紧随其后的 5 个指令包无论是否跳转都会执行。
4. **相邻共享存储。** 每个 Tile 的 64 KB 数据存储位于核心东侧，划分为 4 个 16 KB 单端口逻辑 Bank（每个逻辑 Bank 由 2 个按 16 B 交错的 512×128-bit 单端口物理子 Bank 组成，见 [AM020](https://docs.amd.com/r/en-US/am020-versal-aie-ml) 第 19–20、26、83 页）。阵列内部的核可以用 20-bit 字节地址访问本地及北、南、西三个相邻存储模块，共 4×64 KB（16 个 16 KB 逻辑 Bank），地址范围 `[0x00000, 0x3FFFF]`，同时可见 4×16 把 6-bit 锁。阵列边缘的 Tile 可见的相邻模块相应减少。
5. **计算与数据整形分离。** `vec` 槽负责矩阵乘累加和累加器运算；1D SIMD 运算、比较和 `vshuffle` 在 `mv` 槽；升精度（UPS）、移位舍入饱和（SRS）、4/8-bit 打包解包和稀疏解压嵌在 `lda`、`ldb`、`st` 的访存通路中。

## 1.3 章节结构

AIE2 指令集包含 608 种槽内指令编码、78 种 VLIW 包模板和 393 个汇编助记符。后续各章按功能和发射槽组织：

1. [第 2 章](01_registers_and_types.md)：寄存器、数据类型、舍入与饱和、调用约定。
2. [第 3 章](02_vliw_encoding_and_pipeline.md)：指令包长度编码、78 种包模板、流水级与发射间隔。
3. [第 4 章](03_scalar_and_control_isa.md)：标量运算、除法步进、移位、立即数装载、分支、零开销循环。
4. [第 5 章](04_memory_and_agu_isa.md)：寻址模式、指针运算、标量与向量访存、访存中的 UPS/SRS/打包/解包/稀疏解压。
5. [第 6 章](05_vector_and_permute_isa.md)：1D 向量运算、`vshuffle`、移位、广播与提取、寄存器级精度转换。
6. [第 7 章](06_matrix_and_accum_isa.md)：`conf` 控制字、26 种矩阵模式、`vmul`/`vmac` 及累加器运算。
7. [第 8 章](07_sync_and_stream_isa.md)：锁、Cascade 流、AXI-Stream、`event` 与 `done`。

## 1.4 指令条目格式

第 4～8 章的每个指令族依次给出：功能、汇编语法与变体、槽内编码、操作数约束、语义伪代码与延迟。

### 1.4.1 位域图

编码采用小端位编号：最右侧为 bit 0，最左侧为 bit W−1，W 为所属槽的位宽（16、20、21、22、26 或 42）：

```text
Slot: alu (20-bit) | Format: AIE2_alu_r_rr_inst_alu
 19       15 14       10 9         5 4       1   0
+-----------+-----------+-----------+---------+---+
|   mRx0    |    mRx    |    mRy    |   op    | 1 |
+-----------+-----------+-----------+---------+---+
     5b          5b          5b         4b     1b
```

图中字段分三类：

1. 二进制常量（如 `1`、`00`、`1110`）：固定位，软件必须按图写入。它们多数是区分操作码的位；另有一部分是工具链编码表中固定写 `0` 的保留位（SBZ，Should-Be-Zero），硬件是否检查这些位没有公开资料，写入非零值的行为未定义（待实测，见探针 P-08）。
2. `x`、`xx`：真正的无关位（Don't-Care），只用于工具链编码表中明确标为 dontcare 的位，例如寄存器锁号的 `[14]`、64-bit 标量操作数的低 2 位、`padd*` 的填充位。工具链汇编时写 `0`，反汇编时忽略。软件应写 `0`。
3. 命名字段（如 `mRx0`、`dst`、`imm[10:6]`、`ag_all`）：操作数或子编码。拆到不连续位段的立即数用 `[hi:lo]` 标出各段，如 `movxm` 的 `i[31:12]` 和 `i[11:0]`。

## 1.5 伪代码记法

伪代码采用带位宽的类 C 写法，参照 Arm ASL 和 RISC-V Sail。

- `x[hi:lo]`：取 `x` 的第 lo 至 hi 位，结果右对齐；`{a, b}`：拼接，`a` 在高位。
- `Elem[V, i, esize]`（或 `V.lane<T>[i]`）：向量或累加器 `V` 的第 i 个通道，位范围 `V[(i+1)*esize-1 : i*esize]`，通道 0 在最低字节。
- `SExt(v, N)` / `ZExt(v, N)`：符号扩展 / 零扩展到 N 位；`SInt(v)` / `UInt(v)`：把位串解释为不会溢出的有符号 / 无符号整数。
- `RoundSRS(x, s, crRnd)`：按 `crRnd` 的 10 种模式右移 s 位并舍入，公式见 §2.5.2。`SatSRS(x, W, signed, crSat)`：按 `crSat`（截断、普通饱和、对称饱和）钳位到 W 位，越界时置 `ovf = 1`。
- `Mem[addr, B]`：以字节地址 `addr[19:0]` 小端读写 B 字节，地址向下对齐到访问宽度。
- 读写时刻：每个源操作数在其读取级 `E_r` 采样，目的操作数在写回级 `E_w` 末提交，阶段表见 §3.4.1。在 E1 读取的操作数（大部分标量、AGU 和 1D 向量源）读到本包发射前的值，例如 `add r4, r4, r5; mov r6, r4` 中 `r6` 得到旧的 `r4`。晚读的操作数读的是该级到达时的寄存器值，例如 `vmac` 在 E3 读累加器，`vunpack` 在 E7 读 `w`，`st.s8/s16` 在 E7 读源 `r`，`vlda.ups` 在 E7 读移位量、E8 读 `crSat`。

> [!NOTE]
> Peano 汇编语法中目的操作数在左、源操作数在右，例如 `add r0, r1, r2` 表示 `r0 = r1 + r2`。存储类指令（`st`、`vst`）和流写出指令（`mov MCD, src`）的源寄存器写在前面。具体方向以各条目的伪代码为准。
