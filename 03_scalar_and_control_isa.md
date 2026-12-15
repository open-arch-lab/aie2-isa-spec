# 第 4 章：标量与控制流指令

AIE2 的标量与控制流指令分布在 `alu`（20-bit）、`lng`（42-bit，复用 `alu+mv`）、`mv`（22-bit）和 `lda`（21-bit）四个槽中。多数指令延迟为 1 周期（`mul` 2 周期，`jl` 写 `lr` 4 周期，`mov.d1..d6` 2～7 周期）；分支、调用和返回没有分支预测，都带 5 个延迟槽。

---

## 4.1 双操作数运算

本组包含 `AIE2_alu_r_rr_inst_alu`、`AIE2_mul_r_rr_inst_alu` 与 `AIE2_add_r_ri_inst_alu` 三种 20-bit `alu` 槽编码格式，覆盖全部 32-bit 通用寄存器 `eR`（`r0..r31`）双源运算。

### 4.1.1 槽内逐 bit 二进制编码

```text
Slot: alu (20-bit) | Format: AIE2_alu_r_rr_inst_alu & AIE2_mul_r_rr_inst_alu
 19       15 14       10 9         5 4       1   0
+-----------+-----------+-----------+---------+---+
|   mRx0    |    mRx    |    mRy    |   op    | 1 |
+-----------+-----------+-----------+---------+---+
     5b          5b          5b         4b     1b
```

```text
Slot: alu (20-bit) | Format: AIE2_add_r_ri_inst_alu (ADD Immediate)
 19       15 14       10 9             3 2   1   0
+-----------+-----------+---------------+-----+---+
|   mRx0    |    mRx    |    c7s[6:0]   | 1 1 | 0 |
+-----------+-----------+---------------+-----+---+
     5b          5b            7b         2b   1b
```

### 4.1.2 助记符变体、`op[3:0]` 编码与标志位影响表

| 助记符与语法 | 格式类 | `op[3:0]` | 隐式读 (`Uses`) | 隐式写 (`Defs`) | 延迟 | 精确行为表达式（`dst = mRx, a = mRx0, b = mRy`） |
|---|---|---:|---|---|---:|---|
| `add $mRx, $mRx0, $c7s` | `add_r_ri` | — (`[2:0]=110`) | — | `srCarry` | 1 拍 | `{srCarry, dst} = UInt(a) + UInt(SExt(c7s, 32))` |
| `add $mRx, $mRx0, $mRy` | `alu_r_rr` | `0b0000` | — | `srCarry` | 1 拍 | `{srCarry, dst} = UInt(a) + UInt(b)` |
| `sub $mRx, $mRx0, $mRy` | `alu_r_rr` | `0b0001` | — | `srCarry` | 1 拍 | `dst = a - b`；`srCarry = (UInt(a) >= UInt(b))` |
| `adc $mRx, $mRx0, $mRy` | `alu_r_rr` | `0b0010` | `srCarry` | `srCarry` | 1 拍 | `{srCarry, dst} = UInt(a) + UInt(b) + srCarry` |
| `sbc $mRx, $mRx0, $mRy` | `alu_r_rr` | `0b0011` | `srCarry` | `srCarry` | 1 拍 | `dst = a - b - (1 - srCarry)`（带借位减法） |
| `and $mRx, $mRx0, $mRy` | `alu_r_rr` | `0b0100` | — | — | 1 拍 | `dst = a & b` |
| `or $mRx, $mRx0, $mRy` | `alu_r_rr` | `0b0101` | — | — | 1 拍 | `dst = a \| b`（当 `mRy == mRx0` 时等价于寄存器拷贝） |
| `xor $mRx, $mRx0, $mRy` | `alu_r_rr` | `0b0110` | — | — | 1 拍 | `dst = a ^ b` |
| `eq $mRx, $mRx0, $mRy` | `alu_r_rr` | `0b0111` | — | — | 1 拍 | `dst = (a == b) ? 1 : 0` |
| `ne $mRx, $mRx0, $mRy` | `alu_r_rr` | `0b1000` | — | — | 1 拍 | `dst = (a != b) ? 1 : 0` |
| `ge $mRx, $mRx0, $mRy` | `alu_r_rr` | `0b1001` | — | — | 1 拍 | `dst = (SInt(a) >= SInt(b)) ? 1 : 0` |
| `lt $mRx, $mRx0, $mRy` | `alu_r_rr` | `0b1010` | — | — | 1 拍 | `dst = (SInt(a) < SInt(b)) ? 1 : 0` |
| `geu $mRx, $mRx0, $mRy` | `alu_r_rr` | `0b1011` | — | — | 1 拍 | `dst = (UInt(a) >= UInt(b)) ? 1 : 0` |
| `ltu $mRx, $mRx0, $mRy` | `alu_r_rr` | `0b1100` | — | — | 1 拍 | `dst = (UInt(a) < UInt(b)) ? 1 : 0` |
| `lshl $mRx, $mRx0, $mRy` | `alu_r_rr` | `0b1101` | — | — | 1 拍 | 双向逻辑移位：`SInt32(b) >= 0 ? (a << (b & 31)) : (UInt32(a) >> ((-UInt32(b)) & 31))` |
| `ashl $mRx, $mRx0, $mRy` | `alu_r_rr` | `0b1110` | — | — | 1 拍 | 双向算术移位：`SInt32(b) >= 0 ? (a << (b & 31)) : (SInt32(a) >> ((-UInt32(b)) & 31))` |
| `mul $mRx, $mRx0, $mRy` | `mul_r_rr` | `0b1111` | — | — | 2 拍 | `dst = (SInt(a) * SInt(b))[31:0]`（`E2` 写回；与单拍 `alu` 写回的冲突见 §3.4.2） |

> [!NOTE]
> AIE2 没有单独的 `lshr` / `ashr`。`lshl` 和 `ashl` 按 `mRy` 的符号位 `b[31]`（`SInt32(mRy) < 0`）决定方向，按 `abs(SInt32(mRy)) mod 32` 决定位数。例如 `mRy = +33` 左移 `33 & 31 = 1` 位；`mRy = -4` 时 `lshl` 逻辑右移、`ashl` 算术右移 `4` 位。

---

## 4.2 单操作数运算、除法步进与条件选择

### 4.2.1 槽内逐 bit 二进制编码

```text
Slot: alu (20-bit) | Format: AIE2_alu_r_r_inst_alu (Unary Scalar Ops)
 19       15 14       10 9       6 5           1   0
+-----------+-----------+---------+-------------+---+
|   mRx0    |    mRx    |   op    |    11100    | 0 |
+-----------+-----------+---------+-------------+---+
     5b          5b         4b          5b        1b
```

```text
Slot: alu (20-bit) | Format: AIE2_alu_dstep_inst_alu (DIVS Step)
 19       15 14       10 9         5 4       1   0
+-----------+-----------+-----------+---------+---+
|    s0     |    d0     |    s1     |  1010   | 0 |
+-----------+-----------+-----------+---------+---+
     5b          5b          5b         4b      1b
```

```text
Slot: alu (20-bit) | Format: AIE2_select_r_rr_inst_alu (SEL.EQZ / SEL.NEZ)
 19       15 14       10 9         5   4   3     1   0
+-----------+-----------+-----------+-----+-------+---+
|   mRx0    |    mRx    |    mRy    | sel |  110  | 0 |
+-----------+-----------+-----------+-----+-------+---+
     5b          5b          5b       1b     3b     1b
```

### 4.2.2 编码变体与确定性伪代码

| 助记符与语法 | 格式类 | 子操作码 | 隐式寄存器 | 延迟 | 精确行为说明 |
|---|---|---:|---|---:|---|
| `clb $mRx, $mRx0` | `alu_r_r` | `op = 0000` | — | 1 拍 | 统计前导冗余符号位数（Count Leading Sign Bits，输入 `0` 或 `-1` 返回 `32`） |
| `clz $mRx, $mRx0` | `alu_r_r` | `op = 0001` | — | 1 拍 | 统计前导零位数（Count Leading Zeros，输入 `0` 返回 `32`） |
| `extend.s8 $mRx, $mRx0` | `alu_r_r` | `op = 0010` | — | 1 拍 | `mRx = SExt(mRx0[7:0], 32)` |
| `extend.s16 $mRx, $mRx0` | `alu_r_r` | `op = 0011` | — | 1 拍 | `mRx = SExt(mRx0[15:0], 32)` |
| `extend.u8 $mRx, $mRx0` | `alu_r_r` | `op = 0100` | — | 1 拍 | `mRx = ZExt(mRx0[7:0], 32)` |
| `extend.u16 $mRx, $mRx0` | `alu_r_r` | `op = 0101` | — | 1 拍 | `mRx = ZExt(mRx0[15:0], 32)` |
| `eqz $mRx, $mRx0` | `alu_r_r` | `op = 0110` | — | 1 拍 | `mRx = (mRx0 == 0) ? 1 : 0` |
| `nez $mRx, $mRx0` | `alu_r_r` | `op = 0111` | — | 1 拍 | `mRx = (mRx0 != 0) ? 1 : 0` |
| `abs $mRx, $mRx0` | `alu_r_r` | `op = 1000` | `Defs: srCarry` | 1 拍 | 二补数绝对值，并将原输入符号位写入进位标志 `srCarry = mRx0[31]`（`0x80000000` 回卷为自身且 `srCarry = 1`） |
| `divs $d0, r31, $s0, $s1` | `alu_dstep` | `[4:0]=10100` | 读写 `r31` | 1 拍 | 无符号 32-bit 基 2 恢复余数除法单拍步进（`r31` 持被除数/滚动商，`$s0→$d0` 持部分余数） |
| `sel.eqz $mRx, $mRx0, $mRy, r27` | `select_r_rr` | `sel = 0` | 读 `r27` | 1 拍 | `mRx = (r27 == 0) ? mRx0 : mRy` |
| `sel.nez $mRx, $mRx0, $mRy, r27` | `select_r_rr` | `sel = 1` | 读 `r27` | 1 拍 | `mRx = (r27 != 0) ? mRx0 : mRy` |

```c
// DIVS: 单步无符号恢复余数除法原语 (初始化: r31 = 被除数, rem = 0, s1 = 除数)
// 连续迭代执行 32 次 `divs rem, r31, rem, s1` 后: r31 保存最终 32b 商, rem 保存最终 32b 余数!
uint32_t shifted = ((uint32_t)R[s0] << 1) | ((uint32_t)R[31] >> 31);
bool     ge      = (shifted >= (uint32_t)R[s1]);
R[d0] = ge ? (shifted - (uint32_t)R[s1]) : shifted; // 更新部分余数写入 d0 (下一拍作为 s0 反馈)
R[31] = ((uint32_t)R[31] << 1) | (ge ? 1u : 0u);    // 移入本步商位更新滚动商寄存器 r31
```

---

## 4.3 立即数装载与寄存器传送

为支持在一个 VLIW 包中同时初始化多个指针、步长与通用寄存器，AIE2 在 `mv`、`lda`、`alu`、`lng` 四个槽中均提供了立即数装载与传送指令。

### 4.3.1 槽内逐 bit 二进制编码

```text
Slot: mv (22-bit) | Format: AIE2_mv_cg_inst_mv (MOV $dst, simm10)
 21            15 14               6 5   4   3   2     0
+----------------+------------------+-----+---+---------+
|    dst[6:0]    |     i[9:1]       | 1 1 |i_0|  1 0 0  |
+----------------+------------------+-----+---+---------+
        7b                9b          2b   1b     3b
```

```text
Slot: mv (22-bit) | Format: AIE2_mv_add_inst_mv (ADD.NC $dst, $s0, simm6)
 21            15 14        10 9       6 5   4 3      2 1   0
+----------------+------------+---------+-----+--------+-----+
|    dst[6:0]    |  s0[4:0]   |imm[5:2] | 1 1 |imm[1:0]| 1 1 |
+----------------+------------+---------+-----+--------+-----+
        7b             5b         4b      2b      2b     2b
```

```text
Slot: mv (22-bit) | Format: AIE2_mv_scl_inst_mv (MOV $dst, $src)
 21            15 14             8 7   6 5       2 1   0
+----------------+----------------+-----+---------+-----+
| mMvSclDst[6:0] | mMvSclSrc[6:0] | 1 0 |  1100   | 1 0 |
+----------------+----------------+-----+---------+-----+
        7b               7b         2b      4b      2b
```

```text
Slot: mv (22-bit) | Format: AIE2_mv_delay_inst_mv (MOV.D1 .. MOV.D6)
 21        17 16    15 14            8   7     6   5       2 1   0
+------------+--------+---------------+-------+---+---------+-----+
|  dst[4:0]  |dly[2:1]|   src[6:0]    |dly[0] | 1 |  1100   | 1 0 |
+------------+--------+---------------+-------+---+---------+-----+
      5b         2b          7b          1b    1b     4b      2b
```

```text
Slot: mv (22-bit) | Format: AIE2_mv_cntr2c_inst_mv (MOV r_odd:r_even, cntr)
 21    18 17    15  14  13    10 9      6 5      2 1   0
+--------+--------+---+---------+--------+--------+-----+
|  0000  |dst[2:0]| 0 |  0000   |  0100  |  1100  | 1 0 |
+--------+--------+---+---------+--------+--------+-----+
    4b       3b    1b     4b        4b       4b     2b
```

```text
Slot: lda (21-bit) | Format: AIE2_lda_cg_inst_lda (MOVA $mLdaCg, simm11)
 20                   10 9   8 7              1   0
+-----------------------+-----+----------------+---+
|      c11s[10:0]       | 0 0 |  mLdaCg[6:0]   | 1 |
+-----------------------+-----+----------------+---+
           11b            2b          7b        1b
```

```text
Slot: alu (20-bit) | Format: AIE2_alu_cg_inst_alu (MOVX $dst, simm11)
 19        15 14          9 8           3 2   1   0
+------------+-------------+-------------+-----+---+
|  i[10:6]   |  dst[5:0]   |   i[5:0]    | 0 1 | 0 |
+------------+-------------+-------------+-----+---+
      5b           6b            6b        2b   1b
```

```text
Slot: alu (20-bit) | Format: AIE2_mvx_scl_inst_alu (MOVX $mCRm, $mRx)
 19        15 14       11 10      7   6   5         1   0
+------------+-----------+---------+-----+-----------+---+
|  mRx[4:0]  | mCRm[3:0] |  0000   |  1  |   00000   | 0 |
+------------+-----------+---------+-----+-----------+---+
      5b          4b         4b      1b       5b      1b
```

```text
Slot: lng (42-bit) | Format: AIE2_lng_cg_lng (MOVXM $mMvSclDstCg, simm32)
 41                      22 21            15 14               3 2     0
+--------------------------+----------------+------------------+-------+
|        i [31:12]         |mMvSclDstCg[6:0]|     i [11:0]     |  001  |
+--------------------------+----------------+------------------+-------+
            20b                    7b               12b           3b
```

### 4.3.2 跨槽传送指令对比表

| 助记符与语法 | 所属槽 | 目的寄存器范围（见 §2.2.1） | 源 / 立即数范围 | 延迟 | 架构用途 |
|---|---|---|---|---:|---|
| `mov $dst, $i` | `mv` (22b) | `OP_mMvSclDst`（`r/p/m/dj/dn/dc/s/cr/sr/sp/lc...`） | `simm10`: `[-512, +511]` | 1 拍 | 最紧凑标量/指针/控制字小常数初始化 |
| `mova $mLdaCg, $c11s` | `lda` (21b) | `r0..31`, `p0..7`, `m/dj/dn/dc`, `lc` | `simm11`: `[-1024, +1023]` | 1 拍 | 借闲置 `lda` 槽并行装载 11-bit 常数 |
| `movx $dst, $i` | `alu` (20b) | `r0..31` 或 `lc`（`OP_mAluCg`） | `simm11`: `[-1024, +1023]` | 1 拍 | 借 `alu` 槽装载 `GPR` 或硬件循环计数 `lc` |
| `movxm $dst, $i` | `lng` (42b) | `OP_mMvSclDst` 全域 | `simm32`（20b 寄存器截断取低 20 位） | 1 拍 | 唯一单指令装载完整 32-bit 常数与重定位符号地址的指令 |
| `mov $dst, $src` | `mv` (22b) | `OP_mMvSclDst` | `OP_mMvSclSrc`（含只读 `CORE_ID`） | 1 拍 | 任意标量、AGU、移位、控制与状态寄存器间通用搬运 |
| `movx $mCRm, $mRx` | `alu` (20b) | 控制寄存器 `cr*` | `r0..31` | 1 拍 | 不占 `mv` 槽快速更新 `crRnd` / `crSat` 等控制寄存器 |
| `add.nc $dst, $s0, $imm` | `mv` (22b) | `OP_mMvSclDst` 全域 | `$s0 ∈ eR`, `simm6 ∈ [-32,+31]` | 1 拍 | 不改写 `srCarry` 的跨域加立即数（常用于初始化 `lc`） |
| `mov.d1` / `mov.d2` / `mov.d3` / `mov.d4` / `mov.d5` / `mov.d6` `$dst, $src` | `mv` (22b) | `r0..31` | `OP_mMvSclSrc`, `dly=000..101` | 2..7 拍 | 受控延时流水线寄存器拷贝（`mov.dk` 在 `E(k+1)` 写回，延迟 $k+1$ 拍） |
| `mov $dst, cntr` | `mv` (22b) | `r17:r16 .. r31:r30` (`l0..l7`) | 64-bit `tile_cntr` | 1 拍 | 单周期原子快照读取当前核 64-bit 时钟周期计数器 |

---

## 4.4 分支、调用与零开销循环

### 4.4.1 槽内逐 bit 二进制编码

直接目标地址分支（`j`、`jl`、`jz`、`jnz`）需要承载 20-bit 字节程序地址 `cpmaddr[19:0]`，故统一编码在 42-bit `lng` 槽；间接指针跳转（`j $p`、`jl $p`、`jnzd`）与返回（`ret lr`）编码在 20-bit `alu` 槽：

```text
Slot: lng (42-bit) | Format: AIE2_jump_imm_lng / jump_link_imm_lng / jumpc_imm_lng
 41      37 36                  17  16  15                   3 2     0
+----------+----------------------+----+----------------------+-------+
| mRx/00000|    cpmaddr[19:0]     | op |    0000000000000     |  opc  |
+----------+----------------------+----+----------------------+-------+
     5b              20b            1b           13b             3b
```

```text
Slot: alu (20-bit) | Format: Indirect Jump / Call / Return / JNZD
 19       15 14       10 9       7 6             1   0
+-----------+-----------+---------+---------------+---+
| mRx0/00000| mRx/00000 |   mPm   |    sub_opc    | 0 |
+-----------+-----------+---------+---------------+---+
     5b          5b         3b           6b        1b
```

### 4.4.2 分支与返回指令全表及 5 拍延迟槽语义

| 助记符与语法 | 所属槽 | 字段编码 (`opc` / `sub_opc`) | 隐式副作用 | 分支延迟槽 | 精确控制转移行为 |
|---|---|---|---|:---:|---|
| `j $cpmaddr` | `lng` (42b) | `mRx=0, op=0, opc=010` | — | 5 拍 | 在 5 个延迟槽包执行完毕后，`PC = cpmaddr[19:0]` |
| `jl $cpmaddr` | `lng` (42b) | `mRx=0, op=0, opc=100` | `Defs: lr` (`E4`) | 5 拍 | `lr = PC_after_slot5`（`E4` 拍可见），5 槽后 `PC = cpmaddr` |
| `jz $mRx, $cpmaddr` | `lng` (42b) | `op=0, opc=110` | — | 5 拍 | `E1` 采样 `mRx`：若 `mRx == 0`，5 槽后 `PC = cpmaddr` |
| `jnz $mRx, $cpmaddr` | `lng` (42b) | `op=1, opc=110` | — | 5 拍 | `E1` 采样 `mRx`：若 `mRx != 0`，5 槽后 `PC = cpmaddr` |
| `j $mPm` | `alu` (20b) | `mRx*=0, sub_opc=000100` | — | 5 拍 | `E1` 采样指针 `p`：5 槽后 `PC = p[mPm]` |
| `jl $mPm` | `alu` (20b) | `mRx*=0, sub_opc=010100` | `Defs: lr` (`E4`) | 5 拍 | `lr = PC_after_slot5`，5 槽后 `PC = p[mPm]` |
| `jnzd $mRx, $mRx0, $mPm` | `alu` (20b) | `sub_opc=001100` | `Defs: srCarry` | 5 拍 | 设 `old` 为 `E1` 读到的 `mRx0`：`taken = (old != 0)`；无论是否跳转都写回 `mRx = old - 1`、`srCarry = (UInt(old) >= 1)`（无借位）；`taken` 时 5 槽后跳至 `p[mPm]`。因判定用原值，`mRx` 与 `mRx0` 可为同一寄存器（实测） |
| `ret lr` | `alu` (20b) | `mRx*=0, mPm=0, sub_opc=011000` | `Uses: lr` | 5 拍 | 5 个延迟槽包执行完毕后，`PC = lr` |

> [!NOTE]
> 分支 `B` 之后的 5 个包（$t+1$～$t+5$）是延迟槽，无论是否跳转都会执行。`lr` 指向第 5 个延迟槽之后的包。

延迟槽的内容与控制转移目标有以下约束，违反时行为未定义（UNPREDICTABLE）：

1. 延迟槽内不得放任何控制转移指令（`j`、`jl`、`jz`、`jnz`、`jnzd`、`ret`）。
2. 延迟槽内放 `done`、可能阻塞的 `acq`、`event`，或延迟槽与零开销循环末包（`le`）重叠时的行为没有公开资料，本手册不作规定。
3. 目标对齐：工具链要求函数入口 16 B 对齐（llvm-aie `AIEBaseISelLowering.cpp`：“Functions must be aligned on 16 byte boundaries”），并把调用返回点（`jl` 之后第 6 个包）和零开销循环首包 `ls` 填充到 16 B 边界（llvm-aie 回归用例 `pad-align-w-bundle.mir`）。实测在 16 B 对齐的调用与返回下行为正确。在 8845HS 上还实测了目标位于 2 mod 16 的情形：`j` 目标、`jl` 目标及 `ret` 返回点都能正确到达；但零开销循环的 `ls` 位于 2 mod 16 时只回跳一次，循环体执行两次后落下（`lc = 3` 时 `lc` 停在 2），因此 `ls` 必须 16 B 对齐。只测了 2 mod 16 这一种偏移；其他偏移、间接分支以及 `le` 不对齐的行为未定义。

### 4.4.3 零开销硬件循环（Zero-Overhead Loop, ZOL）状态机

AIE2 支持不占任何分支延迟槽、不在循环体内消耗 `alu`/`lng` 槽位的零开销硬件循环。其机制完全由三个专用寄存器驱动，无需专用跳转指令：

1. 循环前置配置（Prologue）与距离约束：软件通过 `movxm ls, #loop_body_start`、`movxm le, #loop_last_bundle_addr` 及 `movx lc, #N`（或 `add.nc lc, $trip_reg, #adj`）设置循环首包字节地址 `ls`、循环体最后一个 VLIW 包的起始字节地址 `le` 以及正整数迭代次数 `lc = N`（$N \ge 1$）。写 `ls`、`le`、`lc` 的包与 `le` 所指的循环末包之间，程序存储中至少相隔 112 B。工具链按 7 个 16 B 包计算这一距离（llvm-aie `AIE2InstrInfo.cpp`：“112 bytes distance from the loop setup to the loop end label”），不足时填充 `nop` 或展开前序迭代。距离不足时行为未定义。在 8845HS 上以 `lc = 3` 实测（距离指写 `lc` 的包到 `le` 所指末包）：112、96、80 B 都正常执行 3 次；64 B 的结果不稳定（三次运行中两次执行 4 次、一次只执行 1 次）；48、32、16 B 都只执行 1 次，`lc` 保持 3，直接落下。参考硬件的安全下限因此位于 64～80 B 之间，具体位置未确认，软件仍应遵守工具链的 112 B 要求。
2. 硬件自动回跳判定（`PC == le && lc ≠ 1`）：每当取指到达起始地址等于 `le` 的循环末包时，取指状态机检查 32-bit 计数器 `lc`：
   - 若 `lc ≠ 1`：`lc = lc - 1`（模 $2^{32}$），下一拍取指转到 `ls`，无气泡、无延迟槽。
   - 若 `lc == 1`：末包执行后不回跳、不递减，顺序执行 `le` 之后的包。退出后 `lc` 为 `1`，因此 `lc = N` 执行循环体 $N$ 次。
   - 零次迭代：硬件不会在入口跳过循环体。若次数可能为 `0`，软件须在进入前用条件跳转绕过。
   - `lc = 0` 进入循环的行为未定义（UNPREDICTABLE），软件不得依赖。按上述回跳规则，`lc = 0` 回卷到 `0xFFFFFFFF` 后继续循环，等价于 $2^{32}$ 次。在 8845HS 上实测：`ls`、`le` 均 16 B 对齐时，无论 `lc` 由 `movx` 还是 `add.nc` 写入，写 `lc` 的包到 `le` 的距离为 144～208 B，都观察到 `lc` 回卷后继续循环（观察时 `lc` 约为 `0xFFFFFFF0`，循环仍在进行）。`ls` 不按 16 B 对齐（2 mod 16）时，循环体执行两次后落下，与早先观察到的“一次直接落下”表现一致，但后者的触发条件未单独确认。

---

## 4.5 空操作

当软件需要填充流水线等待拍、填充 5 个分支延迟槽，或在特定复合模板中占位对齐时，使用如下 8 条硬件空操作指令：

| 助记符 | 所属发射槽 | 槽位宽 | 槽内精确二进制常量值 | 独立成包机器码（小端十六进制） |
|---|---|---:|---|---|
| `nop` | `nop` | 1-bit | `1'b0` | `0x0001`（2 字节 `I16_NOP`） |
| `nopa` | `lda` | 21-bit | `21'b0_0000_0000_0000_0000_0000` | `0x0000_0019`（4 字节 `I32_LDA`） |
| `nopb` | `ldb` | 16-bit | `16'b0000_0000_0000_0000` | `0x3800_0019`（4 字节 `I32_LDB`） |
| `nops` | `st` | 21-bit | `21'b0_0000_0000_0000_0000_0000` | `0x0800_0019`（4 字节 `I32_ST`） |
| `nopx` | `alu` | 20-bit | `20'b0000_0000_0000_0000_0000` | `0x1000_0019`（4 字节 `I32_ALU`） |
| `nopm` | `mv` | 22-bit | `{16'b0, 4'b1110, 2'b00}` (`0x000038`) | `0x1800_0719`（4 字节 `I32_MV`） |
| `nopv` | `vec` | 26-bit | `{17'b0, 4'b1111, 5'b00000}` (`0x0001E0`) | `0x0000_7809`（4 字节 `I32_VEC`） |
| `nopxm` | `lng` | 42-bit | `42'b0` | `0x0000_0000_0015`（6 字节 `I48_LNG`） |
