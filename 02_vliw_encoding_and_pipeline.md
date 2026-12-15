# 第 3 章：指令包编码与流水线

AIE2 指令编码分两层：外层是 16-bit 对齐、8 档长度（16b～128b）、由包最低位前缀区分的 78 种复合包模板（Composite Formats）；内层是 7 类定宽指令槽（`ldb` 16b、`lda` 21b、`st` 21b、`alu` 20b、`mv` 22b、`vec` 26b、合并槽 `lng` 42b）。满载的 128-bit 包同时携带 6 个槽的指令，只用 2 个格式位；稀疏的标量代码可用 16-bit 或 32-bit 短包，避免定长 VLIW 的 `NOP` 膨胀。

![AIE2 变长 VLIW 指令包前缀编码阶梯与完全暴露流水线 (Exposed Pipeline) 时序](pic/aie2-vliw-pipeline.png)

---

## 3.1 发射槽

AIE2 定义了 7 个指令槽和 1 个只出现在 16-bit 空包与 `I64_NOP_LNG` 中的 1-bit `nop` 槽。各槽的位宽、单独成包的最小长度和典型指令如下（“工具链槽名”是 llvm-aie 中的命名，便于对照源码）：

| 槽位标识符 | 槽净位宽 | 独立最小包长 | 工具链槽名 | 主要功能与典型指令 |
|---|---:|---:|---|---|
| `ldb` | `16-bit` | 32-bit (4B) | `Ldb` | 加载 B（AGU-B）：`vldb`, `vldb.128`, `vldb.unpack`, `vldb.4x`, `vldb.sparse/compr`, `vunpack`, `paddb`, `nopb` |
| `lda` | `21-bit` | 32-bit (4B) | `Lda` | 加载 A（AGU-A），含在线 UPS：`lda*`, `vlda*`, `vlda.ups`, `vlda.conv`, 子字存储 `st.s8/s16`, `mova`, `padda`, `SCD`, `SS`, `nopa` |
| `st` | `21-bit` | 32-bit (4B) | `St` | 存储（AGU-S），含在线 SRS：`st*`, `vst*`, `vst.srs`, `vsrs`, `vst.pack`, `vpack`, `vconv.bf16`, `vfloor`, `padds`, `MCD`, `MS`, `nops` |
| `alu` | `20-bit` | 32-bit (4B) | `Alu` | 32b 标量运算与锁：标量算术逻辑/移位/乘除步进、`movx`、`acq`/`rel`、间接跳转 `j/jl/jnzd`、`ret lr`、`event`、`done`、`nopx` |
| `mv` | `22-bit` | 32-bit (4B) | `Mv` | 1D 向量运算与跨寄存器堆搬运：`vadd/vsub/vcmp/vsel`, `vshuffle`, `vshift`, `vbcst/vinsert/vextract`, `vmov`, `vups`, `vsrsm`, `mov`, `add.nc`, `nopm` |
| `vec` | `26-bit` | 32-bit (4B) | `Vec` | 2D 矩阵乘累加与累加器运算：`vmac[.f]`, `vmul[.f]`, `vaddmac[.f]`, `vmsc[.f]`, `vadd/vsub[.f]`, `vneg[.f]`, `vclr`, `vmov.d`, `nopv` |
| `lng` | `42-bit` | 48-bit (6B) | `Lng` | 占用 `alu + mv` 两槽：`movxm`（32-bit 立即数）、`j` / `jl` / `jz` / `jnz`（20-bit 绝对地址）、`nopxm` |
| `nop` | `1-bit` | 16-bit (2B) | `Nop` | 16-bit 独立空包 `nop`，或与 `lng` 组合为 64-bit 对齐包 `I64_NOP_LNG` |

> [!NOTE]
> `alu`（20b）+ `mv`（22b）= `lng`（42b）。在含 43-bit `alu_mv` 区的包（64b / 80b / 96b / 112b / 128b）中，由 `alu_mv[0]` 选择模式：`alu_mv = {alu[19:0], mv[21:0], 1'b1}` 表示一条 ALU 指令加一条 MV 指令；`alu_mv = {lng[41:0], 1'b0}` 表示一条 `lng` 指令。

---

## 3.2 指令包长度与字节序

### 3.2.1 包长前缀编码（LSB Prefix Tree）

在程序存储器（`.text` 段）中，所有指令包按 小端序（Little-Endian）16-bit 半字流连续紧致存放（包首字节 `Byte[0]` 的 `bit[3:0]` 即整个指令包的最低 4 位 `Inst[3:0]`）。包长由 `Inst[3:0]`（即 `Byte[0]` 的最低 1～4 位）唯一确定：

| 指令包位宽（字节数） | 最低位判别前缀 `Inst[lsb]` | 有效载荷位宽 | 模板数量 | 编码空间占比与用途 |
|---|---:|---:|---:|---|
| 128-bit (16 B) | `...0` (`1-bit`: `Inst[0] = 0`) | 127-bit | 2 种 | 占 50% 顶层编码空间，6 槽全并发包只需 1 位长度标志 |
| 48-bit (6 B) | `...101` (`3-bit`: `Inst[2:0] = 3'b101`) | 45-bit | 9 种 | 占 12.5% 编码空间，承载紧凑双槽包及单条 `lng` 指令 |
| 16-bit (2 B) | `...0001` (`4-bit`: `Inst[3:0] = 4'b0001`) | 12-bit | 1 种 | 占 6.25% 空间，专用于最短 2 字节 `I16_NOP`（`0x0001`） |
| 32-bit (4 B) | `...1001` (`4-bit`: `Inst[3:0] = 4'b1001`) | 28-bit | 6 种 | 占 6.25% 空间，承载 6 类单槽独立指令包 |
| 64-bit (8 B) | `...0011` (`4-bit`: `Inst[3:0] = 4'b0011`) | 60-bit | 11 种 | 占 6.25% 空间，承载双槽（如 `mv+vec`）与三槽访存包 |
| 80-bit (10 B) | `...1011` (`4-bit`: `Inst[3:0] = 4'b1011`) | 76-bit | 21 种 | 占 6.25% 空间，承载三槽计算访存并发包（如 `lda+ldb+vec`） |
| 96-bit (12 B) | `...0111` (`4-bit`: `Inst[3:0] = 4'b0111`) | 92-bit | 20 种 | 占 6.25% 空间，承载四槽包 |
| 112-bit (14 B) | `...1111` (`4-bit`: `Inst[3:0] = 4'b1111`) | 108-bit | 8 种 | 占 6.25% 空间，承载五槽包 |

在汇编语法中，同一 VLIW 包内的多条并发槽指令以分号 `;` 分隔（顺序任意，汇编器会自动匹配能容纳这些槽位的最短合法复合模板）；若程序员需要强制将 48-bit `movxm` 扩充至 64-bit 以对齐后续硬件循环首地址，可在包内显式拼入一条虚拟 `nop`（匹配 `I64_NOP_LNG`）。

---

## 3.3 指令包模板

以下完整给出全部 78 种合法 VLIW 复合包格式（`9 + 20 + 21 + 28 = 78`）的逐比特拼接结构（高位在左、低位 `bit 0` 在右；模板中的常量 `0` 填充位由工具链固定写 `0`，软件必须照写）。

### 3.3.1 16-bit、32-bit 与 128-bit 极简/满配模板（共 9 种）

最常用的 16-bit 空包、32-bit 单槽包及 128-bit 六槽满配包的精确位域框图如下：

```text
Bundle: I16_NOP (16-bit) | Standalone NOP Packet
 15    14                  4 3       0
+-----+---------------------+---------+
| nop |     00000000000     |  0001   |
+-----+---------------------+---------+
  1b            11b             4b
```

```text
Bundle: I32_VEC (32-bit Single-Slot VEC Packet)
 31                                                6 5     4 3       0
+---------------------------------------------------+-------+---------+
|                    vec [25:0]                     |  00   |  1001   |
+---------------------------------------------------+-------+---------+
                         26b                           2b       4b
```

```text
Bundle: I128_LDB_LDA_ST_ALU_MV_VEC (128-bit Full 6-Slot VLIW Packet)
 127    112 111     91 90      70 69      50 49      28   27 26      1   0
+----------+----------+----------+----------+----------+----+---------+---+
| ldb[15:0]| lda[20:0]| st[20:0] | alu[19:0]| mv[21:0] | 1  |vec[25:0]| 0 |
+----------+----------+----------+----------+----------+----+---------+---+
    16b        21b        21b        20b        22b      1b     26b     1b
```

16-bit、32-bit 与 128-bit 全部 9 种模板的精确位串公式汇总如下表：

| 模板名称 | 总位宽 | 并发槽集合 | 完整二进制拼接布局 `{MSB ... LSB}` |
|---|---:|---|---|
| `I16_NOP` | 16b | `nop` | `{nop[0], 11'b0, 4'b0001}` （机器码恒为 `0x0001`） |
| `I32_LDA` | 32b | `lda` | `{5'b00000, lda[20:0], 2'b01, 4'b1001}` |
| `I32_ST` | 32b | `st` | `{5'b00001, st[20:0], 2'b01, 4'b1001}` |
| `I32_ALU` | 32b | `alu` | `{5'b00010, alu[19:0], 3'b001, 4'b1001}` |
| `I32_MV` | 32b | `mv` | `{5'b00011, mv[21:0], 1'b1, 4'b1001}` |
| `I32_LDB` | 32b | `ldb` | `{5'b00111, ldb[15:0], 7'b0000001, 4'b1001}` |
| `I32_VEC` | 32b | `vec` | `{vec[25:0], 2'b00, 4'b1001}` |
| `I128_LDB_LDA_ST_ALU_MV_VEC` | 128b | `ldb; lda; st; alu; mv; vec` | `{ldb[15:0], lda[20:0], st[20:0], alu[19:0], mv[21:0], 1'b1, vec[25:0], 1'b0}` |
| `I128_LDB_LDA_ST_LNG_VEC` | 128b | `ldb; lda; st; lng; vec` | `{ldb[15:0], lda[20:0], st[20:0], lng[41:0], 1'b0, vec[25:0], 1'b0}` |

### 3.3.2 48-bit 与 64-bit 复合模板全表（共 20 种）

48-bit 模板固定以 `3'b101` 结尾（高 45-bit 为 `instr48`）；64-bit 模板固定以 `4'b0011` 结尾（高 60-bit 为 `instr64`）：

| 模板名称 | 总位宽 | 并发槽集合 | 完整二进制拼接布局 `{MSB ... LSB}` |
|---|---:|---|---|
| `I48_LNG` | 48b | `lng` | `{lng[41:0], 3'b010, 3'b101}` |
| `I48_LDA_MV` | 48b | `lda; mv` | `{lda[20:0], mv[21:0], 2'b01, 3'b101}` |
| `I48_LDA_ST` | 48b | `lda; st` | `{lda[20:0], st[20:0], 3'b110, 3'b101}` |
| `I48_LDA_ALU` | 48b | `lda; alu` | `{lda[20:0], alu[19:0], 4'b0011, 3'b101}` |
| `I48_ST_ALU` | 48b | `st; alu` | `{st[20:0], alu[19:0], 4'b0111, 3'b101}` |
| `I48_LDA_LDB` | 48b | `lda; ldb` | `{lda[20:0], ldb[15:0], 8'b00001111, 3'b101}` |
| `I48_LDB_MV` | 48b | `ldb; mv` | `{5'b00000, ldb[15:0], mv[21:0], 2'b00, 3'b101}` |
| `I48_LDB_ST` | 48b | `ldb; st` | `{5'b00001, ldb[15:0], st[20:0], 3'b000, 3'b101}` |
| `I48_LDB_ALU` | 48b | `ldb; alu` | `{5'b00010, ldb[15:0], alu[19:0], 4'b0000, 3'b101}` |
| `I64_ALU_MV` | 64b | `alu; mv` | `{10'b0, alu[19:0], mv[21:0], 1'b1, 7'b0000100, 4'b0011}` |
| `I64_NOP_LNG` | 64b | `nop; lng` | `{nop[0], 9'b0, lng[41:0], 1'b0, 7'b0000100, 4'b0011}` |
| `I64_ALU_VEC` | 64b | `alu; vec` | `{10'b0, alu[19:0], 2'b01, vec[25:0], 2'b10, 4'b0011}` |
| `I64_MV_VEC` | 64b | `mv; vec` | `{5'b0, mv[21:0], 5'b00110, vec[25:0], 2'b10, 4'b0011}` |
| `I64_LDB_VEC` | 64b | `ldb; vec` | `{5'b0, ldb[15:0], 11'b00000000000, vec[25:0], 2'b10, 4'b0011}` |
| `I64_LDA_VEC` | 64b | `lda; vec` | `{lda[20:0], 11'b00000000100, vec[25:0], 2'b10, 4'b0011}` |
| `I64_ST_VEC` | 64b | `st; vec` | `{st[20:0], 11'b00000000010, vec[25:0], 2'b10, 4'b0011}` |
| `I64_ST_MV` | 64b | `st; mv` | `{st[20:0], 9'b0, mv[21:0], 8'b00000000, 4'b0011}` |
| `I64_LDA_LDB_ALU` | 64b | `lda; ldb; alu` | `{lda[20:0], ldb[15:0], alu[19:0], 3'b001, 4'b0011}` |
| `I64_LDA_LDB_ST` | 64b | `lda; ldb; st` | `{lda[20:0], ldb[15:0], st[20:0], 2'b11, 4'b0011}` |
| `I64_ST_LDB_ALU` | 64b | `st; ldb; alu` | `{st[20:0], ldb[15:0], alu[19:0], 3'b101, 4'b0011}` |

### 3.3.3 80-bit 复合模板全表（共 21 种，最低 4 位固定为 `4'b1011`）

| 模板名称 | 并发槽集合 | 高 76-bit `instr80` 精确位域 `{Inst[79:4]}`（低 4 位均为 `4'b1011`） |
|---|---|---|
| `I80_ALU_MV_VEC` | `alu; mv; vec` | `{5'b0, alu[19:0], mv[21:0], 1'b1, vec[25:0], 2'b01}` |
| `I80_LNG_VEC` | `lng; vec` | `{5'b0, lng[41:0], 1'b0, vec[25:0], 2'b01}` |
| `I80_LDA_ALU_MV` | `lda; alu; mv` | `{lda[20:0], 5'b0, alu[19:0], mv[21:0], 1'b1, 7'b0001011}` |
| `I80_LDA_LNG` | `lda; lng` | `{lda[20:0], 5'b0, lng[41:0], 1'b0, 7'b0001011}` |
| `I80_LDA_ALU_VEC` | `lda; alu; vec` | `{lda[20:0], 5'b0, alu[19:0], 2'b00, vec[25:0], 2'b10}` |
| `I80_LDA_LDB_MV` | `lda; ldb; mv` | `{lda[20:0], ldb[15:0], 9'b0, mv[21:0], 8'b11101011}` |
| `I80_LDA_LDB_VEC` | `lda; ldb; vec` | `{lda[20:0], ldb[15:0], 11'b00000011101, vec[25:0], 2'b00}` |
| `I80_LDA_MV_VEC` | `lda; mv; vec` | `{lda[20:0], mv[21:0], 5'b00010, vec[25:0], 2'b00}` |
| `I80_LDA_ST_ALU` | `lda; st; alu` | `{lda[20:0], st[20:0], 11'b0, alu[19:0], 3'b111}` |
| `I80_LDA_ST_MV` | `lda; st; mv` | `{lda[20:0], st[20:0], 4'b0, mv[21:0], 8'b00101011}` |
| `I80_LDA_ST_VEC` | `lda; st; vec` | `{lda[20:0], st[20:0], 6'b001001, vec[25:0], 2'b00}` |
| `I80_LDB_ALU_MV` | `ldb; alu; mv` | `{5'b0, ldb[15:0], 5'b0, alu[19:0], mv[21:0], 1'b1, 7'b0000011}` |
| `I80_LDB_LNG` | `ldb; lng` | `{5'b0, ldb[15:0], 5'b0, lng[41:0], 1'b0, 7'b0000011}` |
| `I80_LDB_ALU_VEC` | `ldb; alu; vec` | `{5'b0, ldb[15:0], 5'b0, alu[19:0], 2'b10, vec[25:0], 2'b10}` |
| `I80_LDB_MV_VEC` | `ldb; mv; vec` | `{5'b0, ldb[15:0], mv[21:0], 5'b00110, vec[25:0], 2'b00}` |
| `I80_ST_LDB_MV` | `st; ldb; mv` | `{st[20:0], ldb[15:0], 9'b0, mv[21:0], 8'b01101011}` |
| `I80_ST_LDB_VEC` | `st; ldb; vec` | `{st[20:0], ldb[15:0], 11'b00000000001, vec[25:0], 2'b00}` |
| `I80_ST_ALU_MV` | `st; alu; mv` | `{st[20:0], 5'b0, alu[19:0], mv[21:0], 1'b1, 7'b0010011}` |
| `I80_ST_LNG` | `st; lng` | `{st[20:0], 5'b0, lng[41:0], 1'b0, 7'b0010011}` |
| `I80_ST_ALU_VEC` | `st; alu; vec` | `{st[20:0], 5'b0, alu[19:0], 2'b01, vec[25:0], 2'b10}` |
| `I80_ST_MV_VEC` | `st; mv; vec` | `{st[20:0], mv[21:0], 5'b00100, vec[25:0], 2'b00}` |

### 3.3.4 96-bit 与 112-bit 复合模板全表（共 28 种）

96-bit 模板最低 4 位固定为 `4'b0111`（下表列高 92-bit `instr96`）；112-bit 模板最低 4 位固定为 `4'b1111`（下表列高 108-bit `instr112`）：

| 模板名称 | 并发槽集合 | 高位载荷 `instr96` / `instr112` 精确位域 |
|---|---|---|
| `I96_LDA_ALU_MV_VEC` | `lda; alu; mv; vec` | `{lda[20:0], alu[19:0], mv[21:0], 1'b1, vec[25:0], 2'b00}` |
| `I96_LDA_LNG_VEC` | `lda; lng; vec` | `{lda[20:0], lng[41:0], 1'b0, vec[25:0], 2'b00}` |
| `I96_ST_ALU_MV_VEC` | `st; alu; mv; vec` | `{st[20:0], alu[19:0], mv[21:0], 1'b1, vec[25:0], 2'b01}` |
| `I96_ST_LNG_VEC` | `st; lng; vec` | `{st[20:0], lng[41:0], 1'b0, vec[25:0], 2'b01}` |
| `I96_LDB_ALU_MV_VEC` | `ldb; alu; mv; vec` | `{ldb[15:0], 1'b0, alu[19:0], mv[21:0], 1'b1, 4'b1010, vec[25:0], 2'b10}` |
| `I96_LDB_LNG_VEC` | `ldb; lng; vec` | `{ldb[15:0], 1'b0, lng[41:0], 1'b0, 4'b1010, vec[25:0], 2'b10}` |
| `I96_LDA_LDB_ALU_MV` | `lda; ldb; alu; mv` | `{lda[20:0], ldb[15:0], 5'b0, alu[19:0], mv[21:0], 1'b1, 7'b0001011}` |
| `I96_LDA_LDB_LNG` | `lda; ldb; lng` | `{lda[20:0], ldb[15:0], 5'b0, lng[41:0], 1'b0, 7'b0001011}` |
| `I96_LDA_LDB_ALU_VEC` | `lda; ldb; alu; vec` | `{lda[20:0], ldb[15:0], 5'b0, alu[19:0], 2'b11, vec[25:0], 2'b10}` |
| `I96_LDA_LDB_MV_VEC` | `lda; ldb; mv; vec` | `{lda[20:0], ldb[15:0], mv[21:0], 5'b00010, vec[25:0], 2'b10}` |
| `I96_LDA_LDB_ALU_ST` | `lda; ldb; alu; st` | `{lda[20:0], ldb[15:0], 5'b0, alu[19:0], st[20:0], 9'b000010011}` |
| `I96_LDA_LDB_ST_MV` | `lda; ldb; st; mv` | `{lda[20:0], ldb[15:0], st[20:0], 4'b0, mv[21:0], 8'b00001111}` |
| `I96_LDA_LDB_ST_VEC` | `lda; ldb; st; vec` | `{lda[20:0], ldb[15:0], st[20:0], 6'b001110, vec[25:0], 2'b10}` |
| `I96_LDA_ST_ALU_MV` | `lda; st; alu; mv` | `{lda[20:0], st[20:0], alu[19:0], mv[21:0], 1'b1, 7'b0000111}` |
| `I96_LDA_ST_LNG` | `lda; st; lng` | `{lda[20:0], st[20:0], lng[41:0], 1'b0, 7'b0000111}` |
| `I96_LDA_ST_ALU_VEC` | `lda; st; alu; vec` | `{lda[20:0], st[20:0], alu[19:0], 2'b00, vec[25:0], 2'b10}` |
| `I96_ST_LDB_ALU_MV` | `st; ldb; alu; mv` | `{st[20:0], ldb[15:0], 5'b0, alu[19:0], mv[21:0], 1'b1, 7'b0000011}` |
| `I96_ST_LDB_LNG` | `st; ldb; lng` | `{st[20:0], ldb[15:0], 5'b0, lng[41:0], 1'b0, 7'b0000011}` |
| `I96_ST_LDB_ALU_VEC` | `st; ldb; alu; vec` | `{st[20:0], ldb[15:0], 5'b0, alu[19:0], 2'b01, vec[25:0], 2'b10}` |
| `I96_ST_LDB_MV_VEC` | `st; ldb; mv; vec` | `{st[20:0], ldb[15:0], mv[21:0], 5'b00110, vec[25:0], 2'b10}` |
| `I112_LDA_LDB_ALU_MV_VEC` | `lda; ldb; alu; mv; vec` | `{lda[20:0], ldb[15:0], alu[19:0], mv[21:0], 1'b1, vec[25:0], 2'b00}` |
| `I112_LDA_LDB_LNG_VEC` | `lda; ldb; lng; vec` | `{lda[20:0], ldb[15:0], lng[41:0], 1'b0, vec[25:0], 2'b00}` |
| `I112_ST_LDB_ALU_MV_VEC` | `st; ldb; alu; mv; vec` | `{st[20:0], ldb[15:0], alu[19:0], mv[21:0], 1'b1, vec[25:0], 2'b01}` |
| `I112_ST_LDB_LNG_VEC` | `st; ldb; lng; vec` | `{st[20:0], ldb[15:0], lng[41:0], 1'b0, vec[25:0], 2'b01}` |
| `I112_LDA_LDB_ALU_MV_ST` | `lda; ldb; alu; mv; st` | `{lda[20:0], ldb[15:0], alu[19:0], mv[21:0], 1'b1, st[20:0], 7'b0000111}` |
| `I112_LDA_LDB_LNG_ST` | `lda; ldb; lng; st` | `{lda[20:0], ldb[15:0], lng[41:0], 1'b0, st[20:0], 7'b0000111}` |
| `I112_LDA_LDB_ALU_ST_VEC` | `lda; ldb; alu; st; vec` | `{lda[20:0], ldb[15:0], alu[19:0], 2'b00, st[20:0], vec[25:0], 2'b10}` |
| `I112_LDA_ST_MV_VEC` | `lda; st; mv; vec` | `{lda[20:0], st[20:0], 16'b0000000000000001, mv[21:0], vec[25:0], 2'b10}` |

---

## 3.4 流水线时序与发射约束

AIE2 执行管线从 `E1`（译码后第一执行拍）延伸到 `E11`（子字存储的写回拍）。硬件不检测数据相关，也不因寄存器相关而停顿，软件必须遵守本节的可见延迟与发射约束。

本节数据的来源与效力：

1. 除标注“实测”的条目外，拍数都来自 llvm-aie `AIE2Schedule.td` 调度模型（itinerary 中的 `OperandCycles`、`Bypass` 与资源占用），尚未逐项在硬件上测量。
2. 违反本节约束的程序行为未定义（UNPREDICTABLE）。公开资料没有说明此时硬件会停顿、写回错误结果还是由汇编器拒绝。已测的一例（§3.4.2 第 1 条）中，硬件既不停顿也不报错，而是静默丢弃一个结果。
3. 拍距一律按发射的指令包计数。核心停顿时在途指令整体冻结，拍距不变（§1.2）。
4. 工具链调度器生成的代码满足这些约束；手写汇编由程序员负责。

### 3.4.1 读写流水级与最小 RAW 发射间隔

记生产者在第 $t$ 拍发射、在 $E_{\text{wb}}$ 级写回目的寄存器，消费者在 $E_{\text{read}}$ 级读取同一寄存器。消费者最早可在第 $t + \Delta t_{\min}$ 拍发射：

$$\Delta t_{\min} = \max\!\big(1,\ E_{\text{wb}} - E_{\text{read}} + 1 - B\big)$$

其中 $B = 1$ 当且仅当生产者的该结果与消费者的该操作数属于同一条旁路（下表“旁路”列，`mv` 槽向量旁路或 `vec` 槽累加器旁路），否则 $B = 0$。消费者在 `E1` 读取且无旁路时 $\Delta t_{\min} = E_{\text{wb}}$；消费者在更晚的级读取（如 `vmac` 在 `E3` 读累加器）时间隔相应缩短。

| 指令分类 | 典型指令族 | 源读取级 $E_{\text{read}}$ | 目的写回级 $E_{\text{wb}}$ | 访存级（工具链模型） | 最小发射间隔与说明 |
|---|---|---:|---:|---:|---|
| 标量单拍运算/移动 | `add/sub/and/shl/sel`, `mov`, `mova`, `movx`, `movxm`, `add.nc`, `padd*` | `E1` | `E1` | — | 对 `E1` 读者 $\Delta t_{\min} = 1$；后自增的 `p`/`dc` 同样下一拍可见 |
| 标量乘法 | `mul` | `E1` | `E2` | — | 对 `E1` 读者 $\Delta t_{\min} = 2$（实测：相隔 2 个包可见） |
| 标量延时搬运 | `mov.d1 .. mov.d6` | `E1` | `E2 .. E7` | — | `mov.dk` 在 `E(k+1)` 写回，对 `E1` 读者 $\Delta t_{\min} = k + 1$（实测 2～7） |
| 子程序调用链接 | `jl` (imm / `$p`) | `E1` | `lr`: `E4` | — | 5 个分支延迟槽（$t+1 .. t+5$ 全部执行），`lr` 在 `E4` 写回 |
| 常规标量/向量/掩码加载 | `lda*`, `vlda`, `vldb*`, `vlda.conv`, `vldb.unpack` | `p/m/dj`: `E1` | `E7` | 读 `E5` | 对 `E1` 读者 $\Delta t_{\min} = 7$（实测：相隔 0～6 个包读到旧值，第 7 个包读到新值） |
| 在线升精度加载 | `vlda[.2d/.3d].ups.*` | `p`:`E1`, `s`:`E7`, `crSat`:`E8` | `E9` | 读 `E5` | `E7` 读 `s0..3`、`E8` 读 `crSat`、`E9` 写回 `bm/cm`（对 `E1` 读者 $\Delta t_{\min} = 9$） |
| 常规标量/向量/打包存储 | `st`, `vst`, `vst.128`, `vst.pack`, `st.tm` | `E1` (`q` 在 `E2`) | — | 写 `E5` | 源寄存器在 `E1` 读取 |
| 在线定点降精度存储 | `vst[.2d/.3d].srs.*` | `E1` | `srSRS_of`: `E3` | 写 `E7` | `srSRS_of` 在 `E3` 更新 |
| 在线浮点降精度存储 | `vst[.2d/.3d].conv.bf16.fp32` | `E1` | `srF2FFlags` | 写 `E7` | 读 `crRnd`/`crF2FMask`，更新 `srF2FFlags`（不改 `srSRS_of`） |
| 子字读改写存储 | `st[.2d/.3d].s8`, `st[.2d/.3d].s16`（`lda` 槽） | `p`: `E1`, `r`: `E7` | — | 读 `E5`，写 `E11` | `E5` 读整字，`E7` 读源 `r` 合并低字节/半字，`E11` 写回；发射约束见 §3.4.2 第 4 条 |
| 1D 向量运算/重排/广播（带旁路） | `vadd/vsub/vsel/vaddsub`, `vlt/vge/veqz`, `vmin_ge/vmax_lt/vmaxdiff_lt/vsub_lt/vsub_ge`, `vabs_gtz/vneg_gtz/vbneg_ltz`, `vband/vbor`, `vshuffle`, `vshift[.align]`, `vbcst[shfl]`, `vextbcst`, `vinsert`, `vextract`, `vpush` | `E1` | `E2` | — | 旁路：`mv` 槽向量旁路。同类指令之间 $\Delta t_{\min} = 1$（实测：`vadd.32` 到 `vadd.32` 相隔 1 个包可见）；到不带旁路的读者（如 `vst`、`vpack`）$\Delta t_{\min} = 2$（实测：`vadd.32` 到 `vst` 相隔 0、1 个包时存储旧值，相隔 2 个包起存储新结果；`vshuffle` 到 `vst` 相隔 2 个包可见） |
| 寄存器搬运 | `vmov`（`mv` 槽） | `E1` | `E2` | — | 只有 `x`/`wl` 操作数（无论作源还是目的）接入 `mv` 槽向量旁路；`wh`、`q`、`am/bm/cm` 操作数不接入，$\Delta t_{\min} = 2$ |
| 寄存器级转换（无结果旁路） | `vpack`, `vconv.bf16.fp32`, `vfloor`（`st` 槽）；`vconv.fp32.bf16`（`mv` 槽） | `E1` | `E2` | — | 结果不经旁路，对任何 `E1` 读者 $\Delta t_{\min} = 2$；`vconv.fp32.bf16` 的 `wl` 源可接收旁路 |
| 寄存器级解包 | `vunpack.*`（`ldb` 槽） | `w`: `E7` | `E7` | — | `$w` 在 `E7` 读取，`$x` 在 `E7` 写回：对 `E1` 读者 $\Delta t_{\min} = 7$；前序 `vlda`（`E7` 写 `w`）到 `vunpack` 的 $\Delta t_{\min} = 1$ |
| 寄存器级升/降精度 | `vups.*`（`mv` 槽）/ `vsrs.*`（`st` 槽）、`vsrsm.*`（`mv` 槽） | `E1` | `E3` / `E4` | — | `vups` 在 `E3` 写回（对 `E1` 读者 3 拍）；`vsrs*` 在 `E3` 写 `srSRS_of`、`E4` 写 `w/x`（4 拍） |
| 2D 整数矩阵乘累加 | `vmac`, `vmul`, `vmsc`, `vaddmac`, `vadd`, `vsub`, `vneg`, `vclr`, `vmov.d` | `x/y/r`: `E1`，`cm_in`: `E3` | `E5` | — | 旁路：`vec` 槽累加器旁路。同 `cm` 的 `vmac→vmac`：$\Delta t_{\min} = 5 - 3 + 1 - 1 = \mathbf{2}$（实测：相隔 1 个包读到旧值，2 个包可见）；交替使用 2 个以上累加器可每拍发射一条；到 `vmov`/`vsrs`（`E1` 读）$\Delta t_{\min} = 5$（实测：`vmul` 到 `vmov` 相隔 5 个包可见） |
| 2D `bf16` 浮点矩阵乘累加 | `vmac.f`, `vmul.f`, `vmsc.f`, `vaddmac.f`, `vadd.f`, `vsub.f`, `vneg.f`, `vclr (bm)` | `x/y/r`: `E1`，`bm_in`: `E3` | `E6` | — | 无旁路。同 `bm` 的 `vmac.f→vmac.f`：$\Delta t_{\min} = 6 - 3 + 1 = \mathbf{4}$（实测：相隔 1～3 个包读到旧值，4 个包可见），因此交替使用 4 个累加器可每拍发射一条；`E7` 读 `crFPMask` 并更新 `srFPFlags` |
| Cascade / AXI-Stream / 锁 | `vmov SCD` / `mov SS` / `acq` / `rel` | `E1` | `SCD/SS`: `E7` | — | `SCD`/`SS` 数据在 `E7` 写回（`srSS0` 在 `E8`）；锁与流指令的间隔见 §3.4.2 第 5 条 |

“访存级”列是工具链模型中存储器被读写的流水级。存储写入对后续加载的可见距离，公开资料与工具链都没有直接给出，下面是实测值，按存储与加载相隔的发射包数计（0 表示同包）：

| 存储 | 加载 | 读到旧值 | 首次读到新值 |
|---|---|---:|---:|
| `st`（32-bit） | `lda`，同地址 | 0 | 1 |
| `vst.srs.d16.s32` | `lda`，同地址 | 0～1 | 2 |
| `st.s8` | `lda`，同地址 | 1～5 | 6 |
| `st.s16` | `lda`，同地址 | 1～5 | 6 |

`st.s8` 与 `lda` 同占 `lda` 槽，不能同包。`st.s16` 与 `st.s8` 同为 `E11` 写，实测可见距离相同（`st.s8` 重测结果一致）。`vst.conv`、`vst.pack` 与向量宽度的加载未单独测量。在测得之前，可参照同类存储的访存级保守处理：例如 `vst.conv` 与 `vst.srs` 同为 `E7` 写，至少隔 2 个包。

### 3.4.2 发射约束（结构冒险）

下列组合即使能装进同一个包、或分处不同的包，也不得按所述拍距发射。规则以“指令 A 在第 $t$ 拍发射”表述。来源均为 llvm-aie `AIE2Schedule.td`（其注释称这些资源对应 AMD 内部 ISA 文档 “Hazards and Conflicts” 一章中的表），除注明外均未实测，违反后果未定义。

1. **结果写回冲突。** 下表同一组内的两条指令，若写回拍 $t + E_{\text{wb}} - 1$ 相同，则不得这样发射，即使两者的目的寄存器不同。例如：`mul` 在 $t$ 发射（`E2` 写回），则 $t+1$ 不得发射单拍 `alu` 写 `r` 指令；`vlda $w` 在 $t$ 发射（`E7`），则 $t+5$ 不得在 `st` 槽发射 `vpack`（`E2`）。`lda r0` 与单拍 `add` 分属不同的组，互不冲突。实测：`mul` 在 $t$、单拍 `add` 在 $t+1$ 发射，两者同拍写回时，无论目的寄存器是否相同，都只有 `add` 的结果被写入，`mul` 的写回被丢弃，核心照常发射、不报错。`lda` 在 $t$、`mova` 在 $t+6$ 写同一个 `r` 时（两者同拍写回），只有 `mova` 的结果留在寄存器中；`vlda $w` 在 $t$、`vpack` 在 $t+5$ 写同一个 `w` 时，只有 `vpack` 的结果留下。相隔其他距离时按各自写回拍的先后正常覆盖（例如 `lda`→`mova` 相隔 5 个包时，读到 `mova` 先写、`lda` 后写的 load 值；相隔 7 个包时读到 `mova` 的值）。这与 `mul`/`add` 一组相同：后发射、短延迟指令的写入保留，先发射指令的写回被丢弃。目的寄存器不同时 load 写回是否同样被丢弃，以及 `vsrs`（`E4`）等其他组合，尚未测量。即使是已测的这几组，本手册仍将违反此规则视为未定义行为。

| 写回组 | 成员（写回级） |
|---|---|
| 标量 X：`alu` 槽写 `r` | 单拍 `alu` 运算与 `movx`（`E1`），`mul`（`E2`） |
| 标量 A：`lda` 槽写 `r` | `mova`（`E1`），`lda*`、`lda.tm`、`mov $r, SS`（`E7`） |
| 标量 M：`mv`/`lng` 槽写标量 | `mov`、`movxm`、`add.nc`（`E1`），`vextract` 与带比较掩码输出的 1D 向量指令（`E2`），`mov.dk`（`E(k+1)`） |
| 向量 A：`st`/`lda` 槽写 `w`/`x` | `vpack`、`vconv.bf16.fp32`、`vfloor`（`E2`），`vsrs`（`E4`），`vlda $w`、`vmov $dst, SCD`（`E7`） |
| 向量 M：`mv` 槽写 `w`/`x` | 1D 向量运算、`vshuffle`、`vmov` 等（`E2`），`vsrsm`（`E4`） |
| 累加器 V：`vec` 槽 | 整数矩阵与累加器指令（`E5`），浮点矩阵与累加器指令（`E6`） |
| 累加器 M：`mv`/`lda` 槽写 `am/bm/cm` | `vmov`、`vshuffle`、`vbcstshfl`、`vconv.fp32.bf16` 写累加器（`E2`），`vups`（`E3`），`vlda $am`、`vlda.conv`、`vmov $bm, SCD`（`E7`），`vlda.ups`（`E9`） |

2. **共享通路冲突。**
   - `lda` 槽的 `vlda.ups` 在 $t$ 发射，则 $t+6$ 不得在 `mv` 槽发射 `vups`。
   - `st` 槽的 SRS 类（`vsrs`、`vst.srs`）与 `mv` 槽的 `vsrsm` 不得同包。
   - `ldb` 槽的 `vldb.4x*` 不得与 `lda` 槽中任何访存类指令（`lda*`、`vlda*`、`st.s8/s16`、`lda.tm`）同包。
   - `lda.tm` 与 `st.tm` 不得同包。
   - `vst.srs` 在 $t$ 发射，则 $t+2$ 不得在 `st` 槽发射其他存储（`st`、`vst`、`vst.128`、`vst.pack`、`vst.conv`、`st.tm`、`st $q`）。
3. **寄存器读口冲突。** 寄存器堆有 4 个共享读口，每个读口每拍只服务一条指令，同拍使用同一读口的两条指令不得发射（同包或因拍距不同而落在同一拍均不可）。括号内为读取所在的级：
   - `R_RV_PORT`（读 `r`）：`st` 槽的 `st`、`st.tm`、`mov ms`、`mov.ph`、`mov.cph` 读数据（`E1`）；`vec` 槽的 `vmac`、`vmul`、`vacc`、`vaddmac`、`vneg*` 等读 `r` 中的 `conf`（`E1`）；子字存储 `st.s8/s16` 读源 `r`（`E7`）。
   - `P_RM_PORT`（读 `p`/`m`/`d*` 等指针类）：间接 `j`/`jl`/`jnzd`、标量 `mov`、`st`、`st.tm`、`mov.cph`（`E1`）。
   - `W_RS_PORT`（读 `w`/`x`）：`vst`、`vst.pack`、`vpack`、`vldb.4x`、Cascade 写、`vfloor`（`E1`）；`vunpack`（`E7`）。
   - `CM_RM_PORT`（读累加器）：`vst.srs`、`vst.conv`、`vst.am`、`vsrs`、`vsrsm`、读累加器的 `vmov`、`vconv`（`E1`）；`vacc`、`vaddmac`（`E3`）。

   例如同一个包里 `st` 槽的 `st r5` 与 `vec` 槽读 `r` 中 `conf` 的 `vmac`，都在 `E1` 使用 `R_RV_PORT`，不得同包；又如 `st.s8` 在 $t$ 发射、`vmac` 在 $t+6$ 发射，两者分别在 `E7` 与 `E1` 读 `r`，落在同一拍，同样冲突。违反本条的后果未定义，尚未实测。

4. **子字存储窗口。** `st.s8/s16` 在 `E5` 读整字、`E11` 写回。工具链保证：与它同包或在其后 6 个包内（$t .. t+6$）不发射其他加载或存储，`vst.srs`/`vst.conv` 不在 $t-2 .. t+4$ 发射。LLVM 把这条约束建模为“弱资源”，注释说明其目的是在读改写期间与其他访存保持距离，并未说明硬件要求。因此本手册规定：在此窗口内访问同一 32-bit 字的结果未定义；此外，编译器不得在子字存储之后恰好相隔 6 个包发射存储，违反视为未定义行为（见下文同拍写冲突）。实测：`st.s8` 在 $t$ 发射后，若在 $t .. t+5$ 用普通 `st` 改写同一个字的其他字节，该写入会被 `st.s8` 在 `E11` 回写的整字覆盖而丢失；$t+6$ 及以后发射的 `st` 不受影响。`st.s16` 同样：在其后 $t .. t+5$ 发射的同字全字存储，最终结果是子字合并值；$t+6 .. t+10$ 发射的全字存储生效（全字存储相隔 0～10 个包均已测）。这与 `st.s8` 在 `E5` 读出整字、在 `E11` 写回合并结果的模型一致。同拍写冲突：`st.s16` 之后恰好相隔 6 个包发射的 `st`，无论写同一个字、同 bank 的另一个字还是另一个 bank 的字，`st.s16` 的子字写回都会丢失（之后读回该字的旧值），核心不停顿、不报错，计时不多一拍；相隔 0～5、7～12 个包时子字写回正常。原因是 `st.s16` 在 `E11` 写 SRAM，相隔 6 个包的 `st` 在 `E5` 写 SRAM，两者同拍，后发射的存储被写入，子字写回被丢弃。这与上述“整字 `st` 在 0～5 个包内被子字写回覆盖、6 个包起不受影响”一致。
5. **锁与流指令的间隔。** 锁指令（`acq`/`rel` 及其 `.cond` 形式）占用 `E2..E5`。工具链让流指令的下列区间不与之重叠：`mov $r, SS` 的 `E1..E7`、`mov ms` 的 `E2..E3`、`mov.ph`/`mov.cph` 的 `E2..E6`、Cascade 读写的 `E2..E7`。这是调度模型中的弱约束，硬件是否要求未公开。
6. **锁与访存的间隔。** 硬件不保证锁指令与前后访存的顺序，由编译器按最小间隔调度。llvm-aie 的 `LockDelays` 调度变换按 `getLockStallDelay` / `getLockResumeDelay` 计算：
   - 存储到锁指令：存储的最后访存拍 $-2+1$，即 `st` 4 个包、`vst.srs` 6 个包、`st.s8`（子字，`E11` 写）10 个包。
   - 锁指令到之后的访存：$8-$ 首次访存拍 $+1$，`acq` 之后的 `lda` 为 4 个包。

   源码注释称这些是保守值，因为锁请求到达核心的延迟在 ISA 中没有完整描述。Peano 编译“写缓冲区后释放锁”的 kernel 时生成的间隔确为 4/6/10 个包。实测：消费者核在 `acq` 之后相隔 1～3 个包执行 `lda`，即使生产者早已写完并 `rel`、消费者在 `acq` 处停顿了约 145 拍，仍读到旧值；相隔 4 个包起稳定读到新值。因此 `acq` 之后 3 个包内的访存可能在锁获取生效之前执行。存储到 `rel` 一侧：消费者为相邻核（`acq` 后隔 4 个包读）时，`st`、`vst.srs`、`st.s8` 在相隔 1～12 个包都读到新值，但这条路径从 `rel` 到消费者实际访存约 5～6 拍，不足以暴露更短的窗口，所以不能由此得出存储的最小提交距离；消费者为本 Tile 的 MM2S DMA（BD 带锁获取）时，`st` 从相隔 1 个包起稳定读到新值，`st.s8` 在相隔 1 个包时 3 次中有 1 次读到旧值、相隔 2 个包起稳定读到新值，说明 `rel` 不会等待此前的子字存储写完；`rel` 先于存储执行时 DMA 读到旧值（3/3）。实测与上述间隔不矛盾。`st.s16` 之后相隔 1～12 个包执行 `rel`，相邻 Tile 的核心获取该锁后读到的都是新值；`vst.conv.bf16.fp32` 之后相隔 1～12 个包执行 `rel`，由 MM2S DMA 获取锁后读出的都是新值，即这两种情形相隔 1 个包已足够（对照：先 `rel`、再存储时读到旧值）。同一个包内的情形、锁请求经 MM 的情形以及 `st.s8`/`vst.pack` 等其他存储类型未测。

> [!NOTE]
> 实现说明（非规范性）：以上规则是对参考实现调度模型的 ISA 级改写，用来解释这些约束的来源。llvm-aie 用以下资源名建模：写回组依次对应 `R_WX_PORT`、`R_WA_PORT`、`RS_WM_PORT`、`W_WA_PORT`、`W_WM_PORT`、`CM_WA_PORT`、`CM_WM_PORT`（即各寄存器堆的写口）；共享通路依次对应 `UPS_UNIT`（`vlda.ups` 在 itinerary 第 6 拍即 `E7`、`vups` 在 `E1` 使用）、`UPPER_SRS`（三者都在 `E1` 使用）、`LOAD_UNIT_A`（`E2`）、`PROC_BUS`（`E1`）、`STORE_UNIT`（普通存储 `E2`、`vst.srs` `E4`、`st.s8/s16` `E8`）；子字存储窗口对应 `PART_WORD_STORE`（`st.s8/s16` 占用 `E1..E7`，其他访存以弱资源方式在 `E1` 或 `E3` 检查）；锁与流的间隔对应 `SEMAPHORE`（锁指令强占用，流指令弱占用）。读口对应 `R_RV_PORT`（读 `r`）、`P_RM_PORT`（读 `p`/`m`/`d*`）、`W_RS_PORT`（读 `w`/`x`）、`CM_RM_PORT`（读累加器），均按 itinerary 的拍数占用，见第 3 条。旁路网络名为 `MOV_Bypass`（`mv` 槽向量旁路）和 `VEC_Bypass`（`vec` 槽累加器旁路）。itinerary 的第 $c$ 拍（从 0 计）对应 `E(c+1)`。
