# 第 7 章：矩阵与累加器指令

AIE2 的 26-bit `vec` 槽用于二维张量收缩和宽累加器运算，不含 1D 混洗或访存寻址。槽内只编码寄存器编号和静态加减极性；分块形状、元素位宽、A/B 符号、第一累加器清零、16-bit 预左移和复数逐项符号掩码由 32-bit 控制字寄存器 `$c`（`conf`）给出。`vec` 槽共有 14 个编码格式（含 `nopv`、`vmov.d`、`vclr`），覆盖 `int8×int4`、`int8`、`int16/int32`、`cint16/cint32`、`bfloat16` 及 2:4 结构化稀疏。每条指令的乘加数由模式决定，见 §7.1.2。

> [!NOTE]
> 实现说明（非规范性）：吞吐不属于指令集。AM020 第 56 页表 7 给出 int8×int8 每拍 256 MAC、bf16 每拍 128 MAC；同页注 5 说 int8×int4 “以与 int8×int8 相同的性能仿真”，第 83 页却写 “512 (4b x 8b) MAC”，两处原文互相矛盾。模式表中 int8×int4 的 512 是每条指令的乘加数，不代表每拍吞吐。

同一累加器上相邻两条 `vmac` 至少间隔 2 拍（整数）或 4 拍（`bf16`），交替使用多个累加器时可每拍发射一条。这两个间隔由工具链调度模型推出，尚未实测（§3.4.1）。

![AIE2 VEC 槽 2D 矩阵乘累加阵列 (VMAC) 数据流与多精度张量形状](pic/aie2-vmac-datapath.png)

---

## 7.1 矩阵控制字 conf

带 `$c` 操作数的 `vec` 槽指令在 `E1` 读取通用寄存器 `$c`（常数由 `mov` / `movxm` 装载，也可运行时构造）。其 32-bit 位域定义如下：

```text
Register: conf ($c in r0..r31, 32-bit Matrix & Accumulator Control Word)
 31                    16 15 14  13   12   11   10    9     8   7       5 4     3 2     1   0
+------------------------+-----+----+----+----+-----+-----+-----+---------+-------+-------+---+
|     sub_mask [15:0]    | 0 0 |sub2|sub1|sub0|shf16|sgn_x|sgn_y| variant | bmode | amode |z_a|
+------------------------+-----+----+----+----+-----+-----+-----+---------+-------+-------+---+
           16b             2b    1b   1b   1b   1b    1b    1b      3b       2b      2b    1b
```

### 7.1.1 `conf` 各字段逐位功能说明

1. `conf[0]`（`zero_acc`）：置 `1` 时，`E3` 阶段将第一输入累加器 `acc1` 视为全零。循环首条 `vmac` 因此无需前置 `vclr` 或改用 `vmul`。
2. `conf[2:1]`（`amode`）：累加器通道位宽。`0` = `v32acc32`（32×32b 整数）；`1` = `v16acc64`（16×64b 整数/复数）；`2` = `v16accfloat`（16×FP32）。
3. `conf[4:3]`（`bmode`）：输入元素位宽组合。`0` = 窄乘（如 `8b×4b` 或 `32b×16b`）；`1` = `8b×8b`；`2` = `16b×8b`；`3` = `16b×16b`（含 `bf16×bf16`）。
4. `conf[7:5]`（`variant`）：在给定 `(amode, bmode)` 下选择收缩方式：2D GEMM、卷积 `conv`、逐通道点积 `elem` 或 2:4 稀疏，见 §7.1.2。
5. `conf[8]`（`sgn_y`）、`conf[9]`（`sgn_x`）：分别为 B（`$s2`）和 A（`$s1`）的符号位，`1` = 有符号，`0` = 无符号。四种符号组合均支持。
6. `conf[10]`（`shift16`）：置 `1` 时先计算 `acc1 << 16` 再加本拍乘积，用于以两拍 `16b×16b` 合成 `32b×16b` 或 `32b×32b` 乘法。浮点乘加也使用 `shift16`。置位时将 `acc1` 各通道的 32 位数据左移 16 位，丢弃移出的高位，再将所得位模式按 `fp32` 解释。
7. `conf[11]`（`sub0` / `sub_mul`）、`conf[12]`（`sub1` / `sub_acc1`）、`conf[13]`（`sub2` / `sub_acc2`）：运行时取负位，分别作用于乘积 `A×B`、`acc1`、`acc2`。
8. `conf[31:16]`（`sub_mask`）：16-bit 复数逐项符号掩码（工具链 `aiev2_compute_control` 以 `sub_mask << 16` 打包，不截断）。`aiev2_core.h` 预定义的取值都只用到低 8 位：复数乘 `(ar+j·ai)(br+j·bi)` 用 `OP_TERM_NEG_COMPLEX = 0x0A`，共轭 X 用 `0xA0`，共轭 Y 用 `0x50`，同时共轭用 `0xFA`，蝶形用 `0x9C`/`0xC6`。高 8 位 `conf[31:24]` 目前没有已知语义，软件应写 `0`，非零时的行为未定义。

### 7.1.2 硬件矩阵/卷积/逐元素/稀疏模式 `(amode, bmode, variant)` 对照总表

下表列出全部 26 种合法模式。`conf[15:14]` 保留，软件应写 `0`。保留位非零、或使用下表未列出的 `(amode, bmode, variant)` 组合时，行为未定义。在 8845HS 上的实测如下：
- 用整数 `vmul` 扫描全部 128 种 `(amode, bmode, variant)`，用 `vmul.f` 扫描 `amode = 2` 的全部 32 种，读出完整 1024-bit 累加器：26 种合法模式在各自正确的指令形式（稠密或稀疏）下结果非零且互不相同；稀疏模式改用稠密指令形式时输出全零。
- 未列出的组合大多输出全零；整数 `vmul` 的 `(1, 1, 0..4)` 与合法的 `(1, 3, 0..4)` 结果完全相同；整数 `vmul` 在 `amode = 2、3`、`variant = 0、1` 时，部分输出与合法模式 `(0, 0, 1)` 相同；`vmul.f` 的 `(2, 0..2, 0)`、`(2, 0..2, 1)` 分别与 `(2, 3, 0)`、`(2, 3, 1)` 相同。整数 `vmul` 配浮点模式 `(2, 3, 0/1)` 时低一半输出非零、高一半为零。
- `conf[14]`、`conf[15]`、`conf[24..31]` 置 1，结果与基线相同。所有情形核心都继续运行。

这些只是本次输入下的观测，不构成保证，未列出组合与保留位非零仍未定义。

| 累加器类型 (`amode`) | `bmode` | `variant` | 形状标识 | 左操作数 A (`$s1`) | 右操作数 B (`$s2`) | 每条指令乘加数 ($M \times K \times N$ 或并行度) |
|---|---:|---:|---|---|---|---|
| `v32acc32` (`0`) | `0` | `0` | `4x16_16x8` | `x`: `v64(u)int8` | `x`: `v128(u)int4` | 稠密 INT8×INT4：$4 \times 16 \times 8 = 512\text{ MAC}$ |
| `v32acc32` (`0`) | `0` | `1` | `4x32_32x8` | `y`: `v128(u)int8` | `qx`: `v256(u)int4_sparse` | 2:4 稀疏 INT8×INT4：等效 $4 \times 32 \times 8 = 1024\text{ MAC}$ |
| `v32acc32` (`0`) | `1` | `0` | `4x8_8x8` | `x`: `v64(u)int8` | `x`: `v64(u)int8` | 稠密 INT8 GEMM：$4 \times 8 \times 8 = 256\text{ MAC}$ |
| `v32acc32` (`0`) | `1` | `1` | `elem_32_2` | `x`: `v64(u)int8` | `x`: `v64(u)int8` | 32 通道 × 2 深度逐对点积（64 MAC） |
| `v32acc32` (`0`) | `1` | `2` | `conv_4x4_8ch` | `x`: `v64(u)int8` | `x`: `v64(u)int8` | 8 通道 $4\times 4$ 卷积局部累加 |
| `v32acc32` (`0`) | `1` | `3` | `conv_8x8_4ch` | `x`: `v64(u)int8` | `x`: `v64(u)int8` | 4 通道 $8\times 8$ 卷积局部累加 |
| `v32acc32` (`0`) | `1` | `4` | `conv_32x8` | `x`: `v64(u)int8` | `x`: `v64(u)int8` | 32 点 × 8 抽头 1D/2D 深度可分离卷积（256 MAC） |
| `v32acc32` (`0`) | `1` | `5` | `4x16_16x8` (稀疏) | `x`: `v64(u)int8` | `qx`: `v128(u)int8_sparse` | 2:4 稀疏 INT8 GEMM：等效 $4 \times 16 \times 8 = 512\text{ MAC}$ |
| `v32acc32` (`0`) | `2` | `0` | `4x4_4x8` | `x`: `v32(u)int16` | `x`: `v64(u)int8` | 混合精度 INT16×INT8：$4 \times 4 \times 8 = 128\text{ MAC}$ |
| `v32acc32` (`0`) | `2` | `1` | `4x4_4x4_2ch` | `x`: `v32(u)int16` | `x`: `v64(u)int8` | 双通道 $4 \times 4 \times 4$ INT16×INT8 乘加 |
| `v32acc32` (`0`) | `3` | `0` | `4x2_2x8` | `x`: `v32(u)int16` | `x`: `v32(u)int16` | 稠密 INT16×INT16 (acc32)：$4 \times 2 \times 8 = 64\text{ MAC}$ |
| `v32acc32` (`0`) | `3` | `1` | `elem_32` | `x`: `v32(u)int16` | `x`: `v32(u)int16` | 32 通道 INT16 逐元素对位乘法（Element-wise，32 MAC） |
| `v16acc64` (`1`) | `0` | `0` | `4x2_2x4` | `x`: `v16(u)int32` | `x`: `v32(u)int16` | 高精 INT32×INT16：$4 \times 2 \times 4 = 32\text{ MAC}$ |
| `v16acc64` (`1`) | `0` | `1` | `elem_8` (复数) | `x`: `v8cint32` | `x`: `v16cint16` | 8 通道复数 `cint32 × cint16` 逐元素乘加 |
| `v16acc64` (`1`) | `2` | `0` | `2x8_8x8` | `x`: `v32(u)int16` | `x`: `v64(u)int8` | 64b 累加 INT16×INT8：$2 \times 8 \times 8 = 128\text{ MAC}$ |
| `v16acc64` (`1`) | `2` | `1` | `4x8_8x4` | `x`: `v32(u)int16` | `x`: `v64(u)int8` | 64b 累加 INT16×INT8：$4 \times 8 \times 4 = 128\text{ MAC}$ |
| `v16acc64` (`1`) | `2` | `2` | `2x16_16x8` (稀疏) | `x`: `v32(u)int16` | `qx`: `v128(u)int8_sparse` | 2:4 稀疏 INT16×INT8：等效 $2 \times 16 \times 8 = 256\text{ MAC}$ |
| `v16acc64` (`1`) | `3` | `0` | `2x4_4x8` | `x`: `v32(u)int16` | `x`: `v32(u)int16` | 64b 累加 INT16×INT16：$2 \times 4 \times 8 = 64\text{ MAC}$ |
| `v16acc64` (`1`) | `3` | `1` | `4x4_4x4` | `x`: `v32(u)int16` | `x`: `v32(u)int16` | 64b 累加 INT16×INT16：$4 \times 4 \times 4 = 64\text{ MAC}$ |
| `v16acc64` (`1`) | `3` | `2` | `elem_16_2` | `x`: `v32(u)int16` | `x`: `v32(u)int16` | 16 通道 × 2 深度 INT16 点积（32 MAC） |
| `v16acc64` (`1`) | `3` | `3` | `conv_16x4` | `x`: `v32(u)int16` | `x`: `v32(u)int16` | 16 点 × 4 抽头 INT16 FIR 滤波/卷积（64 MAC） |
| `v16acc64` (`1`) | `3` | `4` | `elem_8_2` (复数) | `x`: `v16cint16` | `x`: `v16cint16` | 8 通道 × 2 深度复数 `cint16 × cint16` 点积（32 实乘加） |
| `v16acc64` (`1`) | `3` | `5` | `2x8_8x8` (稀疏) | `x`: `v32(u)int16` | `qx`: `v64(u)int16_sparse` | 2:4 稀疏 INT16×INT16：等效 $2 \times 8 \times 8 = 128\text{ MAC}$ |
| `v16accfloat` (`2`) | `3` | `0` | `4x8_8x4` (`bf16`) | `x`: `v32bfloat16` | `x`: `v32bfloat16` | 稠密 BF16 GEMM：$4 \times 8 \times 4 = 128\text{ FMA} \to 16\times\text{fp32}$ |
| `v16accfloat` (`2`) | `3` | `1` | `elem_16_2` (`bf16`) | `x`: `v32bfloat16` | `x`: `v32bfloat16` | 16 通道 × 2 深度 `bf16` 分组乘加（32 FMA） |
| `v16accfloat` (`2`) | `3` | `2` | `4x16_16x4` (稀疏) | `y`: `v64bfloat16` | `qx`: `v64bf16_sparse` | 2:4 稀疏 BF16 GEMM：等效 $4 \times 16 \times 4 = 256\text{ FMA}$ |

---

## 7.2 矩阵乘与乘累加

### 7.2.1 源操作数字段 `core1[7:0]` 的三种稠密/稀疏子模式

矩阵乘与乘加指令用 8-bit `core1[7:0]` 字段区分稠密、窄稀疏和宽稀疏三种输入：

| 输入密度变体 | 汇编操作数形式 | 8-bit `core1[7:0]` 精确位布局 | 说明 |
|---|---|---|---|
| `dense`（稠密） | `$s1 ∈ x0..11`, `$s2 ∈ x0..11` | `{ s1[3:0], s2[3:0] }` | 左右矩阵均为 512-bit `x` 寄存器 |
| `sparse_narrow`（窄稀疏） | `$xs1 ∈ x0..11`, `$qxs2 ∈ qx0..3` | `{ xs1[3:0], 2'b11, qxs2[1:0] }` | 左矩阵 512b `x`，右矩阵 640b `qx`（`xs1` 不取 `12..15`，与下式不冲突） |
| `sparse_wide`（宽稀疏） | `$ys1 ∈ y2..5`, `$qxs2 ∈ qx0..3` | `{ 2'b11, ys1[1:0], 2'b11, qxs2[1:0] }` | 左矩阵 1024b `y2..y5`（编码 `00..11`），右矩阵 640b `qx0..qx3` |

### 7.2.2 槽内逐 bit 二进制编码（26-bit `VEC` 槽）

整数矩阵指令 `vec[0] = 0`，目的寄存器为 4-bit `cm0..cm8`；`bfloat16` 矩阵指令 `vec[0] = 1`，目的寄存器为 5-bit `bml0..bmh8`。

整数格式的两个取负位 `m3 = vec[3]`、`m2 = vec[2]` 含义随形式而变：

- 非 `addmac` 形式（`bit[16] = 0`）：`m3 = mdm`（乘积取负），`m2 = md1`（`acc1` 取负）。
- `addmac` 形式（`bit[16] = 1`）：`m3 = md2`（`acc2` 取负），`m2 = mdm`（乘积取负）。

浮点格式只有 `mdm = vec[2]`（乘积取负）和 `b1 = vec[1]`（`addmac` 形式）。

```text
Slot: vec (26-bit) | Format: Integer VMUL (acc1=1111) / VMAC (b16=0) / VADDMAC (b16=1)
 25      21 20       17  16  15            8 7         4   3     2   1   0
+----------+-----------+----+---------------+-----------+-----+-----+---+---+
|  c [4:0] |acc1 / 1111|0/1 |  core1 [7:0]  | dst / acc2| m3  | m2  | 0 | 0 |
+----------+-----------+----+---------------+-----------+-----+-----+---+---+
     5b         4b       1b        8b            4b       1b    1b   1b  1b
```

```text
Slot: vec (26-bit) | Format: BFloat16 VMUL.F (acc1=11111) / VMAC.F (b1=0) / VADDMAC.F (b1=1)
 25      21 20        16 15                8 7          3   2    1    0
+----------+------------+-------------------+------------+-----+----+---+
|  c [4:0] |acc1 / 11111|    core1 [7:0]    | dst / acc2 | mdm |0/1 | 1 |
+----------+------------+-------------------+------------+-----+----+---+
     5b          5b              8b               5b       1b   1b   1b
```

### 7.2.3 矩阵乘与乘累加助记符、编码位与数学公式总表

`VADDMAC*`（双累加器乘加）的目的寄存器必须等于第一累加器（`$dst == $acc1`），槽内 `[7:4]`（整数）或 `[7:3]`（浮点）改为编码第二累加器 `$acc2`。

| 助记符（各含稠密/窄稀疏/宽稀疏 3 变体） | 精度域 | `bit[16]` | 整数 `(m3, m2)` / 浮点 `(mdm, b1)` | 延迟 | 精确矩阵代数语义（记 $P = \text{MatMul}(s_1, s_2, c)$） |
|---|---|---:|---:|---:|---|
| `vmul $dst, $s1, $s2, $c` | 整数 `cm` | `0` (`acc1=1111`) | `(mdm=0, 0)` | 5 拍 | `$dst = +P` |
| `vnegmul $dst, $s1, $s2, $c` | 整数 `cm` | `0` (`acc1=1111`) | `(mdm=1, 0)` | 5 拍 | `$dst = -P` |
| `vmac $dst, $acc1, $s1, $s2, $c` | 整数 `cm` | `0` | `(mdm=0, md1=0)` | 5 拍 | `$dst = +acc_1 + P` |
| `vmsc $dst, $acc1, $s1, $s2, $c` | 整数 `cm` | `0` | `(mdm=1, md1=0)` | 5 拍 | `$dst = +acc_1 - P` |
| `vnegmac $dst, $acc1, $s1, $s2, $c` | 整数 `cm` | `0` | `(mdm=1, md1=1)` | 5 拍 | `$dst = -acc_1 - P` |
| `vnegmsc $dst, $acc1, $s1, $s2, $c` | 整数 `cm` | `0` | `(mdm=0, md1=1)` | 5 拍 | `$dst = -acc_1 + P` |
| `vaddmac $acc1, $acc1, $acc2, $s1, $s2, $c` | 整数 `cm` | `1` | `(md2=0, mdm=0)` | 5 拍 | `$acc_1 = (acc_1 + acc_2) + P` |
| `vaddmsc $acc1, $acc1, $acc2, $s1, $s2, $c` | 整数 `cm` | `1` | `(md2=0, mdm=1)` | 5 拍 | `$acc_1 = (acc_1 + acc_2) - P` |
| `vsubmac $acc1, $acc1, $acc2, $s1, $s2, $c` | 整数 `cm` | `1` | `(md2=1, mdm=0)` | 5 拍 | `$acc_1 = (acc_1 - acc_2) + P` |
| `vsubmsc $acc1, $acc1, $acc2, $s1, $s2, $c` | 整数 `cm` | `1` | `(md2=1, mdm=1)` | 5 拍 | `$acc_1 = (acc_1 - acc_2) - P` |
| `vmul.f $dst, $s1, $s2, $c` | 浮点 `bm` | — (`acc1=11111`) | `(mdm=0, b1=0)` | 6 拍 | `$dst = +P_{\text{bf16}\to\text{fp32}}$（写 `srFPFlags`） |
| `vnegmul.f $dst, $s1, $s2, $c` | 浮点 `bm` | — (`acc1=11111`) | `(mdm=1, b1=0)` | 6 拍 | `$dst = -P_{\text{bf16}\to\text{fp32}}$ |
| `vmac.f $dst, $acc1, $s1, $s2, $c` | 浮点 `bm` | — | `(mdm=0, b1=0)` | 6 拍 | `$dst = acc_1 + P_{\text{bf16}\to\text{fp32}}$ |
| `vmsc.f $dst, $acc1, $s1, $s2, $c` | 浮点 `bm` | — | `(mdm=1, b1=0)` | 6 拍 | `$dst = acc_1 - P_{\text{bf16}\to\text{fp32}}$ |
| `vaddmac.f $acc1, $acc1, $acc2, $s1, $s2, $c` | 浮点 `bm` | — | `(mdm=0, b1=1)` | 6 拍 | `$acc_1 = (acc_1 + acc_2) + P_{\text{bf16}\to\text{fp32}}$ |
| `vaddmsc.f $acc1, $acc1, $acc2, $s1, $s2, $c` | 浮点 `bm` | — | `(mdm=1, b1=1)` | 6 拍 | `$acc_1 = (acc_1 + acc_2) - P_{\text{bf16}\to\text{fp32}}$ |

```c
// 整数矩阵乘累加统一模算术与动态符号异或规则 (32-bit 通道模 2^32, 64-bit 通道模 2^64):
// 指令静态取负位 (instr_sub_mul, instr_sub_acc1, instr_sub_acc2) 与 conf.sub0/1/2 按位异或生效!
bool eff_sub_mul  = conf.sub0 ^ instr_sub_mul;
bool eff_sub_acc1 = conf.sub1 ^ instr_sub_acc1;
bool eff_sub_acc2 = conf.sub2 ^ instr_sub_acc2;

// 以稠密 INT8 4x8x8 (amode=0, bmode=1, variant=0) 为例的逐通道计算:
for (int m = 0; m < 4; ++m) {
    for (int n = 0; n < 8; ++n) {
        uint32_t dot = 0;
        for (int k = 0; k < 8; ++k) {
            int32_t a_val = conf.sgn_x ? (int8_t)A_u8[m * 8 + k] : (int32_t)A_u8[m * 8 + k];
            int32_t b_val = conf.sgn_y ? (int8_t)B_u8[k * 8 + n] : (int32_t)B_u8[k * 8 + n];
            dot += (uint32_t)(a_val * b_val);
        }
        uint32_t lhs = conf.zero_acc ? 0u : ((uint32_t)CM[acc1].lane_s32[m * 8 + n] << (conf.shift16 ? 16 : 0));
        uint32_t rhs = has_acc2 ? (uint32_t)CM[acc2].lane_s32[m * 8 + n] : 0u;
        uint32_t sum = (eff_sub_acc1 ? (0u - lhs) : lhs)
                     + (eff_sub_acc2 ? (0u - rhs) : rhs)
                     + (eff_sub_mul  ? (0u - dot) : dot);
        CM[dst].lane_s32[m * 8 + n] = (int32_t)sum;
    }
}
```

其余模式与浮点累加规则如下：

1. 卷积与分组点积（`conv_*` / `elem_*`）：对通道数 $C$、抽头数 $T$、输出数 $O$ 的卷积模式，第 `lane` 个累加器输出 $\sum_{t=0}^{T-1} A[\text{lane} + t\cdot C] \times B[(\text{lane} \bmod C) + t\cdot C]$；对深度 $D$ 的 `elem` 模式，输出 $\sum_{t=0}^{D-1} A[\text{lane} + t\cdot O] \times B[\text{lane} + t\cdot O]$。
2. 复数乘加与 `sub_mask`（`elem_8_2` / `elem_8`）：实部在偶索引、虚部在奇索引。实部累加 `ar*br`（掩码位 `2t`）与 `ai*bi`（位 `2t+1`），虚部累加 `ar*bi`（位 `2t+4`）与 `ai*br`（位 `2t+5`），每项当 `((sub_mask >> bit) & 1)` 为 `1` 时取负（故标准复乘 `ar*br - ai*bi` 设 `0x0A`）；`cint32 × cint16` 将 32b 左操作数拆为无符号低 16b 与受 `sgn_x` 控制的高 16b（左移 16 位）分别应用位 `0..1` 与 `2..3`。
3. 2:4 稀疏右矩阵解包（`qx = {q[127:0], x[511:0]}`）。设右矩阵为 `K` 行、`N` 列，行、列和槽均从 0 编号。
   - 128 位掩码 `q` 按列排布。第 `n` 列第 `k` 行的 8 位元素对应位号 `n*K + k`。16 位元素（含 `bf16`）对应从 `2*(n*K + k)` 起的相邻两位，两位取或决定是否选中。
   - 每列沿 `K` 维每 4 行为一组。压缩数据 `x` 按行排布，组号为 `g` 的槽 `s` 在第 `n` 列的下标为 `(2*g + s)*N + n`。选中两个位置时按行号递增使用槽 0、1。只选中一个位置时，组内位置 0、1 使用槽 0，位置 2、3 使用槽 1。选中超过两个时该组贡献为零。
   - `int4` 以字节为单位套用上述 8 位规则，此时 `N = 4`。每字节装同一行相邻两列，低 4 位为偶数列，高 4 位为奇数列。
   - 浮点宽稀疏模式下，未选中的位置不产生乘积项，也不参与异常判定。选中且权重为零的位置仍执行乘法。
4. `bfloat16` 归约与异常状态（[AM020](https://docs.amd.com/r/en-US/am020-versal-aie-ml) / [XAPP1406](https://docs.amd.com/r/en-US/xapp1406-aie-ml-fp-computation)）：每输出通道将本拍 $K$ 个 `bf16×bf16` 精确乘积项与输入 `fp32` 累加项统一取最大指数，将各尾数就近偶舍入对齐至共同 23-bit 小数位后一次定点求和、归一化并按近偶舍入写回 `bm`（次正规输出刷零置 `Zero|Tiny`，上溢置 `Inf|Huge`，`Inf*0` 或 `NaN` 置 `Invalid`，在 `E7` 按 `(flags & crFPMask)` 黏滞或入 `srFPFlags`）。在 8845HS 上的实测（本次位值：Zero = `0x01`、Inf = `0x02`、Invalid = `0x04`、Tiny = `0x08`、Huge = `0x10`）：
   - `bf16` `vmul.f`、`crFPMask = 31`、`srFPFlags` 初值 0：Inf × 0 置 Invalid（`0x04`）；上溢（`0x7F7F × 0x7F7F`）置 Inf 与 Huge（`0x12`）；正规数相乘下溢（`0x0080 × 0x0080`）置 Zero 与 Tiny（`0x09`）；结果恰为零（`0 × 1.0`）只置 Zero（`0x01`）；次正规输入（`0x0001 × 0x0001`）得 `0x09`；正常输入不置位。
   - `crFPMask` 逐位过滤：只有掩码打开的位会被置上（例如上溢时掩码 `0x02` 只得 `0x02`、`0x10` 只得 `0x10`）。

---

## 7.3 累加器运算

以下 `vec` 槽指令用于两个累加器相加减、取负或清零（如 Cascade 归约、K 维分块合并）。输入累加器在 `E3` 读取，整数 `E5` 写回，浮点 `E6` 写回。

### 7.3.1 槽内逐 bit 二进制编码

```text
Slot: vec (26-bit) | Format: Integer VACC (1110) / VNEG (b16=1,1111) / VCLR (b16=0,1111)
 25      21 20       17  16  15        12 11       8 7         4   3     2   1   0
+----------+-----------+----+------------+----------+-----------+-----+-----+---+---+
|  c / 0   | acc1 / 0  |0/1 | 1110/1111  |acc2 / 0  | dst [3:0] | md2 | md1 | 0 | 0 |
+----------+-----------+----+------------+----------+-----------+-----+-----+---+---+
     5b         4b       1b       4b          4b         4b       1b    1b   1b  1b
```

```text
Slot: vec (26-bit) | Format: Floating-Point VACC.F (Row 1) & VNEG.F / VCLR_BF (Row 2)
 25      21 20        16  15 14   13 12        8 7          3   2   1    0
+----------+------------+----+------+-----------+------------+-----+------+
| c [4:0]  | acc1 [4:0] |md1 |  00  | acc2[4:0] | dst [4:0]  | md2 |  10  |
+----------+------------+----+------+-----------+------------+-----+------+
     5b          5b       1b    2b       5b           5b       1b     2b
 25      21 20        16 15       12 11        8 7          3 2          0
+----------+------------+-----------+-----------+------------+------------+
|  c / 0   |acc1 / 11111|   1111    |   0000    | dst [4:0]  |    001     |
+----------+------------+-----------+-----------+------------+------------+
     5b          5b          4b          4b           5b           3b
```

### 7.3.2 纯累加器指令变体表

| 助记符与语法 | 目标域 | 精确 26-bit 编码公式 `{vec[25:0]}` | 延迟 | 逐通道运算语义 |
|---|---|---|---:|---|
| `vadd $dst, $acc1, $acc2, $c` | `cm0..8` | `{c[4:0], acc1[3:0], 1'b0, 4'b1110, acc2[3:0], dst[3:0], 4'b0000}` | 5 拍 | `$dst = +acc_1 + acc_2`（通道宽由 `$c.amode` 指定为 32b/64b） |
| `vsub $dst, $acc1, $acc2, $c` | `cm0..8` | `{c[4:0], acc1[3:0], 1'b0, 4'b1110, acc2[3:0], dst[3:0], 4'b1000}` | 5 拍 | `$dst = +acc_1 - acc_2` |
| `vnegsub $dst, $acc1, $acc2, $c` | `cm0..8` | `{c[4:0], acc1[3:0], 1'b0, 4'b1110, acc2[3:0], dst[3:0], 4'b0100}` | 5 拍 | `$dst = -acc_1 + acc_2` |
| `vnegadd $dst, $acc1, $acc2, $c` | `cm0..8` | `{c[4:0], acc1[3:0], 1'b0, 4'b1110, acc2[3:0], dst[3:0], 4'b1100}` | 5 拍 | `$dst = -acc_1 - acc_2` |
| `vneg $dst, $acc1, $c` | `cm0..8` | `{c[4:0], acc1[3:0], 1'b1, 4'b1111, 4'b0000, dst[3:0], 4'b0100}` | 5 拍 | `$dst = -acc_1` |
| `vclr $dst` (`cm0..8`) | `cm0..8` | `{9'b000000000, 1'b0, 4'b1111, 4'b0000, dst[3:0], 4'b1000}` | 5 拍 | 1024-bit `$dst = 0`（无源寄存器依赖） |
| `vadd.f` / `vsub.f` `$dst, $acc1, $acc2, $c` | `bm0..8` | `{c[4:0], acc1[4:0], 1'b0, 2'b00, acc2[4:0], dst[4:0], md2, 2'b10}` | 6 拍 | `md2=0`: `acc1+acc2`; `md2=1`: `acc1-acc2` (`16×fp32`) |
| `vnegsub.f` / `vnegadd.f` | `bm0..8` | `{c[4:0], acc1[4:0], 1'b1, 2'b00, acc2[4:0], dst[4:0], md2, 2'b10}` | 6 拍 | `md2=0`: `-acc1+acc2`; `md2=1`: `-acc1-acc2` (`16×fp32`) |
| `vneg.f $dst, $acc1, $c` | `bm0..8` | `{c[4:0], acc1[4:0], 4'b1111, 4'b0000, dst[4:0], 3'b001}` | 6 拍 | 16×`fp32` 逐元素取负 |
| `vclr $dst` (`bml0..bmh8`) | `bm0..8` | `{5'b00000, 5'b11111, 4'b1111, 4'b0000, dst[4:0], 3'b001}` | 6 拍 | 512-bit `$dst = 0`。工具链调度模型（`II_VCLRf`）显示它在 `E7` 读 `crFPMask`、写 `srFPFlags`；在 8845HS 上实测，`crFPMask` 取 0、1、2、4、8、16、31，`srFPFlags` 初值为 `0`、`0x0A`、`0x1F` 时，`vclr bml0`/`vclr bmh0` 都不改变 `srFPFlags`；结果为零也不置 Zero 位。`vclr` 在置位 Invalid 的 `vmul.f` 之后相隔 1～8 个包发射，也不会清掉该位。即实测效果等同于不更新 `srFPFlags` |
