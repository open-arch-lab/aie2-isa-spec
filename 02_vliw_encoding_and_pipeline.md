# 第 3 章：指令包编码与流水线

AIE2 指令编码分两层：外层是 16-bit 对齐、8 档长度（16b～128b）、由包最低位前缀区分的 78 种复合包模板（Composite Formats）；内层是 7 类定宽指令槽（`ldb` 16b、`lda` 21b、`st` 21b、`alu` 20b、`mv` 22b、`vec` 26b、合并槽 `lng` 42b）。满载的 128-bit 包可同时驱动 6 个功能单元，只用 2 个格式位（编码效率 98.4%）；稀疏的标量代码可用 16-bit 或 32-bit 短包，避免定长 VLIW 的 `NOP` 膨胀。

![AIE2 变长 VLIW 指令包前缀编码阶梯与完全暴露流水线 (Exposed Pipeline) 时序](pic/aie2-vliw-pipeline.png)

---

## 3.1 发射槽

AIE2 硬件解码器定义了 7 个实指令槽与 1 个仅用于包长消歧的虚拟空槽（`nop`），其精确位宽、单独成包最小字节数及功能边界对比如下：

| 槽位标识符 | 槽净位宽 | 独立最小包长 | 硬件译码命名空间 | 核心执掌单元与典型指令 |
|---|---:|---:|---|---|
| `ldb` | `16-bit` | 32-bit (4B) | `Ldb` | Load Unit B + AGU-B：`vldb`, `vldb.128`, `vldb.unpack`, `vldb.4x`, `vldb.sparse/compr`, `vunpack`, `paddb`, `nopb` |
| `lda` | `21-bit` | 32-bit (4B) | `Lda` | Load Unit A + AGU-A + UPS：`lda*`, `vlda*`, `vlda.ups`, `vlda.conv`, 子字存储 `st.s8/s16`, `mova`, `padda`, `SCD`, `SS`, `nopa` |
| `st` | `21-bit` | 32-bit (4B) | `St` | Store Unit + AGU-S + SRS：`st*`, `vst*`, `vst.srs`, `vsrs`, `vst.pack`, `vpack`, `vconv.bf16`, `vfloor`, `padds`, `MCD`, `MS`, `nops` |
| `alu` | `20-bit` | 32-bit (4B) | `Alu` | 32b 标量 ALU + 锁控制：标量算术逻辑/移位/乘除步进、`movx`、`acq`/`rel`、间接跳转 `j/jl/jnzd`、`ret lr`、`event`、`done`、`nopx` |
| `mv` | `22-bit` | 32-bit (4B) | `Mv` | 1D 向量引擎 + 跨堆搬运：`vadd/vsub/vcmp/vsel`, `vshuffle`, `vshift`, `vbcst/vinsert/vextract`, `vmov`, `vups`, `vsrsm`, `mov`, `add.nc`, `nopm` |
| `vec` | `26-bit` | 32-bit (4B) | `Vec` | 2D 矩阵张量引擎 + 累加器 ALU：`vmac[.f]`, `vmul[.f]`, `vaddmac[.f]`, `vmsc[.f]`, `vadd/vsub[.f]`, `vneg[.f]`, `vclr`, `vmov.d`, `nopv` |
| `lng` | `42-bit` | 48-bit (6B) | `Lng` | 占用 `alu + mv` 两槽：`movxm`（32-bit 立即数）、`j` / `jl` / `jz` / `jnz`（20-bit 绝对地址）、`nopxm` |
| `nop` | `1-bit` | 16-bit (2B) | `Nop` | 16-bit 独立空包 `nop`，或与 `lng` 组合为 64-bit 对齐包 `I64_NOP_LNG` |

> [!NOTE]
> `alu`（20b）+ `mv`（22b）= `lng`（42b）。在含 43-bit `alu_mv` 区的包（64b / 80b / 96b / 112b / 128b）中，由 `alu_mv[0]` 选择模式：`alu_mv = {alu[19:0], mv[21:0], 1'b1}` 表示一条 ALU 指令加一条 MV 指令；`alu_mv = {lng[41:0], 1'b0}` 表示一条 `lng` 指令。

---

## 3.2 指令包长度与字节序

### 3.2.1 无前缀歧义包长判别树（LSB Prefix Tree）

在程序存储器（`.text` 段）中，所有指令包按 小端序（Little-Endian）16-bit 半字流连续紧致存放（包首字节 `Byte[0]` 的 `bit[3:0]` 即整个指令包的最低 4 位 `Inst[3:0]`）。取指对齐器只需检查 `Byte[0]` 的最低 1～4 位，就能在单拍内零歧义确定当前 VLIW 包的总字节长度：

| 指令包位宽（字节数） | 最低位判别前缀 `Inst[lsb]` | 有效载荷位宽 | 模板数量 | 编码空间占比与设计考量 |
|---|---:|---:|---:|---|
| 128-bit (16 B) | `...0` (`1-bit`: `Inst[0] = 0`) | 127-bit | 2 种 | 占 50% 顶层编码空间，6 槽全并发包只需 1 位长度标志 |
| 48-bit (6 B) | `...101` (`3-bit`: `Inst[2:0] = 3'b101`) | 45-bit | 9 种 | 占 12.5% 编码空间，承载紧凑双槽包及单条 `lng` 指令 |
| 16-bit (2 B) | `...0001` (`4-bit`: `Inst[3:0] = 4'b0001`) | 12-bit | 1 种 | 占 6.25% 空间，专用于最短 2 字节 `I16_NOP`（`0x0001`） |
| 32-bit (4 B) | `...1001` (`4-bit`: `Inst[3:0] = 4'b1001`) | 28-bit | 6 种 | 占 6.25% 空间，承载 6 类单槽独立指令包 |
| 64-bit (8 B) | `...0011` (`4-bit`: `Inst[3:0] = 4'b0011`) | 60-bit | 11 种 | 占 6.25% 空间，承载高频双槽（如 `mv+vec`）与三槽访存包 |
| 80-bit (10 B) | `...1011` (`4-bit`: `Inst[3:0] = 4'b1011`) | 76-bit | 21 种 | 占 6.25% 空间，承载三槽计算访存并发包（如 `lda+ldb+vec`） |
| 96-bit (12 B) | `...0111` (`4-bit`: `Inst[3:0] = 4'b0111`) | 92-bit | 20 种 | 占 6.25% 空间，承载四槽主力内循环包 |
| 112-bit (14 B) | `...1111` (`4-bit`: `Inst[3:0] = 4'b1111`) | 108-bit | 8 种 | 占 6.25% 空间，承载五槽高密并发包 |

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

## 3.4 流水线时序与资源冲突

AIE2 执行管线横跨 `E1`（译码后第一执行拍）至 `E11`（最深子字读改写提交拍）。由于没有硬件数据相关停顿互锁，编译器和汇编程序员必须严格遵守下表的可见延迟（Latency）与物理写端口冲突规则。

### 3.4.1 读写流水级、写回拍与最小 RAW 发射间隔总表

调度时须区分指令的目的写回阶段 $E_{\text{wb}}$ 与生产者—消费者最小发射间隔 $\Delta t_{\min}$：若生产者在第 $t$ 周期发射并在阶段 $E_{\text{wb}}$ 写回寄存器，消费者在自身阶段 $E_{\text{read}}$ 读取同一寄存器（旁路可节省 $B \in \{0, 1\}$ 拍），则消费者最早可在第 $t + \Delta t_{\min}$ 周期发射：

$$\Delta t_{\min} = \max\!\big(1,\ E_{\text{wb}} - E_{\text{read}} + 1 - B\big)$$

当消费者在 `E1` 读取且无旁路（$E_{\text{read}} = 1, B = 0$）时，$\Delta t_{\min} = E_{\text{wb}}$；当消费者在更晚流水级读取（如 `vmac` 在 `E3` 读取累加器）时，发射间隔按上式相应缩短：

| 指令分类 | 典型指令族 | 源读取阶段 $E_{\text{read}}$ | 目的写回阶段 $E_{\text{wb}}$ | SRAM 阶段 | 关键最小发射间隔 $\Delta t_{\min}$ 与调度规则 |
|---|---|---:|---:|---:|---|
| 标量单拍运算/移动 | `add/sub/and/shl/sel`, `mov`, `mova`, `movx`, `movxm`, `add.nc`, `padd*` | `E1` | `E1` | — | 对 `E1` 读者 $\Delta t_{\min} = 1$（下一拍立即可用）；后自增 `p`/`dc` 同样 1 拍可见 |
| 标量乘法 | `mul` | `E1` | `E2` | — | 对 `E1` 读者 $\Delta t_{\min} = 2$（中间至少隔 1 个包） |
| 标量延时搬运 | `mov.d1 .. mov.d6` | `E1` | `E2 .. E7` | — | `mov.dk` 在 `E(k+1)` 写回，对 `E1` 读者 $\Delta t_{\min} = k + 1$（实测 `2..7` 拍） |
| 子程序调用链接 | `jl` (imm / `$p`) | `E1` | `lr`: `E4` | — | 固定 5 个分支延迟槽（$t+1 .. t+5$ 全部执行），`lr` 在 `E4` 写回 |
| 常规标量/向量/掩码加载 | `lda*`, `vlda`, `vldb*`, `vlda.conv`, `vldb.unpack` | `p/m/dj`: `E1` | `E7` | `E5` (读) | `E7` 写回，对 `E1` 读者 $\Delta t_{\min} = 7$（实测相隔 0..6 个包读旧值，第 7 个包读新值） |
| 在线升精度加载 | `vlda[.2d/.3d].ups.*` | `p`:`E1`, `s`:`E7`, `crSat`:`E8` | `E9` | `E5` (读) | `E7` 读 `s0..3`、`E8` 读 `crSat`、`E9` 写回 `bm/cm`（对 `E1` 读者 $\Delta t_{\min} = 9$） |
| 常规标量/向量/打包存储 | `st`, `vst`, `vst.128`, `vst.pack`, `st.tm` | `E1` (`q` 在 `E2`) | — | `E5` (写) | 源寄存器在 `E1` 读取，数据在 `E5` 写入本地或邻核 SRAM |
| 在线定点降精度存储 | `vst[.2d/.3d].srs.*` | `E1` | `srSRS_of`: `E3` | `E7` (写) | 穿过 SRS 舍入饱和管线，`srSRS_of` 在 `E3` 更新，SRAM 在 `E7` 写入 |
| 在线浮点降精度存储 | `vst[.2d/.3d].conv.bf16.fp32` | `E1` | `srF2FFlags` | `E7` (写) | 读取 `crRnd`/`crF2FMask`，更新浮点转换标志 `srF2FFlags`（不改 `srSRS_of`），`E7` 写 SRAM |
| 子字读改写存储 | `st[.2d/.3d].s8`, `st[.2d/.3d].s16` (`lda` 槽) | `p`: `E1`, `r`: `E7` | — | 读 `E5`, 写 `E11` | `E5` 读整字 → `E7` 才读源标量 `r` 合并低字节/半字 → `E11` 写回 SRAM |
| 1D 向量算术/混洗/移位 | `vadd/vsub/vsel/vcmp`, `vshuffle`, `vshift`, `vbcst`, `vinsert`, `vextract`, `vmov`, `vpack`, `vconv`, `vfloor` | `E1` | `E2` | — | 同处于 `MOV_Bypass` 域（$B=1$）时可紧邻转发；到无旁路 `E1` 读者（如 `vst`）$\Delta t_{\min} = 2$ |
| 寄存器级解包 | `vunpack.*` (`ldb` 槽) | `w`: `E7` | `E7` | — | `E7` 读 `w`、当拍写 `x`；前序 `vlda` 在 $t$ 拍写 `w` 时，最早 $t+1$ 拍发射 |
| 寄存器级升/降精度 | `vups.*` (`mv` 槽) / `vsrs.*` (`st` 槽), `vsrsm.*` (`mv` 槽) | `E1` | `E3` / `E4` | — | `vups` 在 `E3` 写回（对 `E1` 读者 3 拍）；`vsrs*` 在 `E3` 写 `srSRS_of`、`E4` 写 `w/x`（4 拍） |
| 2D 整数矩阵乘累加 | `vmac`, `vmul`, `vmsc`, `vaddmac`, `vadd`, `vsub`, `vneg`, `vclr`, `vmov.d` | `x/y/r`: `E1`, `cm_in`: `E3` | `E5` (`VEC_Bypass`: $B=1$) | — | 同 `cm` 累加 `vmac→vmac`：$\Delta t_{\min} = 5 - 3 + 1 - 1 = \mathbf{2}$ 拍；交错使用 $\ge 2$ 个独立 `cm` 即可每拍满吞吐 `II = 1`；到 `vmov`/`vsrs`（`E1` 读）$\Delta t_{\min} = 5$ 拍 |
| 2D `bf16` 浮点矩阵乘累加 | `vmac.f`, `vmul.f`, `vmsc.f`, `vaddmac.f`, `vadd.f`, `vsub.f`, `vneg.f`, `vclr (bm)` | `x/y/r`: `E1`, `bm_in`: `E3` | `E6` ($B=0$) | — | 同 `bm` 累加 `vmac.f→vmac.f`：$\Delta t_{\min} = 6 - 3 + 1 = \mathbf{4}$ 拍（交错 4 个 `bm` 达 `II = 1`，见 [AM020](https://docs.amd.com/r/en-US/am020-versal-aie-ml) 第 66 页）；`E7` 更新 `srFPFlags` |
| Cascade / AXI-Stream / 锁 | `vmov SCD` / `mov SS` / `acq` / `rel` | `E1` | `SCD/SS`: `E7` | — | `SCD`/`SS` 数据在 `E7` 写回（`srSS0` 在 `E8`）；`acq`/`rel` 在 `E2..E5` 占用 `SEMAPHORE` |

### 3.4.2 跨槽结构冒险（Structural Hazards）清单

即使两条指令处于不同 VLIW 发射槽且能塞进同一个指令包，若它们在同一未来时钟周期争用同一个物理寄存器堆写端口或共享硬件单元，汇编器/硬件仍会产生跨槽结构冲突：

1. 多周期与单周期写端口碰撞（WAW / Write-Port Hazard）：
   - 例如第 $t$ 拍发射 7 周期 `lda r0, [p0]`（将在 $t+6$ 占用 `R_WA_PORT`），或发射 2 周期 `mul r1, r2, r3`（将在 $t+1$ 占用 `R_WX_PORT`），若在第 $t+1$ 拍同时发射单周期 `add r4, r5, r6`（当拍也要占用 `R_WX_PORT`），两者将在同一拍争用 `R_WX_PORT` 写口——编译器必须在 $t+1$ 拍避开 `R_WX_PORT` 写指令。
2. 共享量化与访存功能部件冲突：
   - `UPS_UNIT` 冲突：`lda` 槽的 `vlda.ups` 在发射后第 7 拍（`E7`）占用共享 `UPS_UNIT`，而 `mv` 槽的寄存器级 `vups` 在 `E1` 占用同一个 `UPS_UNIT`——因此第 $t$ 拍发射 `vlda.ups` 后，第 $t+6$ 拍禁止发射 `vups`。
   - `UPPER_SRS` 冲突：`st` 槽的 `vsrs`/`vst.srs` 与 `mv` 槽的 `vsrsm` 在 `E2` 共享高位 SRS 通路 `UPPER_SRS`，不能在同一拍双发。
   - `LOAD_UNIT_A` 跨槽借用冲突：`ldb` 槽的 4 路聚集指令 `vldb.4x*` 在 `E2` 会借用 A 通道 `LOAD_UNIT_A`，因此不能与普通 `lda`/`vlda` 同拍发射。
   - 子字存储（`st.s8` / `st.s16`）排他窗口：由于 `st.s8/s16` 执行横跨 `E5`（读）至 `E11`（写）的 7 拍读改写原子序列，紧随其后的 6 拍内不得发射触碰 `PART_WORD_STORE` 保护窗口的其他 SRAM 访存指令。
