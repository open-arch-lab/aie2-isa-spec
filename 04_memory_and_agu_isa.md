# 第 5 章：访存指令

每个 Tile 的 64 KB 数据存储在程序员视角下分为 4 个 16 KB Bank，地址映射见 §1.2.1。核心每拍最多可经 `lda`（21-bit 槽，256-bit 读）、`ldb`（16-bit 槽，256-bit 读）和 `st`（21-bit 槽，256-bit 写）三个访存槽各发起一次访问。同一拍内多个请求落在同一 Bank 时，轮转仲裁每拍放行一个，其余请求方停顿 1 拍后重试（[AM020](https://docs.amd.com/r/en-US/am020-versal-aie-ml) 第 26 页）。每个槽有独立的 20-bit 三维 AGU，在同一拍内更新指针和维度计数器，不占用算术槽。

访存通道还附带格式转换：`lda` 支持 `UPS` 和 `bf16→fp32`；`ldb` 支持 4b/8b `UNPACK`、`4X` 子字聚集和 2:4 稀疏解压 `SPARSE/COMPR`；`st` 支持 `SRS`、`PACK` 和 `fp32→bf16`。

![AIE2 三维 AGU 步进判定与三个访存端口](pic/aie2-agu-ups-srs.png)

---

## 5.1 寻址模式

访存指令的槽内编码由寻址子字段与操作码、寄存器字段拼接而成。寻址子字段共三套：13-bit `ag_all`、9-bit `ag_nospill`、8-bit `ag_no_imm`，本章各指令均引用其中之一。

### 5.1.1 三套通用 AGU 子字段逐 bit 编码总表

| 寻址模式与语法 | `ag_all`（13-bit：`lda`/`st` 常规访存） | `ag_nospill`（9-bit：`ldb` / 子字 / `UPS` / `SRS` / `PACK`） | `ag_no_imm`（8-bit：`vldb.128` / `vldb.unpack`） | 立即数缩放步长（Scale） |
|---|---|---|---|---|
| 寄存器变址 `[$ptr, $dj]` | `{ptr[2:0], dj[2:0], 3'b100, 4'b0010}` | `{ptr[2:0], dj[2:0], 3'b100}` | `{ptr[2:0], dj[2:0], 2'b00}` | 字节偏移 `EA = ptr + dj`（`ptr` 不变） |
| 立即数变址 `[$ptr, $imm]` | `{ptr[2:0], imm[5:0], 4'b1010}` (`6b`) | `{ptr[2:0], imm[2:0], 3'b011}` (`3b`) | 不支持 | 32b标量:`×4`; 128b`q`:`×16`; 256b向量:`×32`; 8b/16b:`×1` |
| 1D 寄存器后自增 `[$ptr], $mod` | `{ptr[2:0], mod[2:0], 3'b010, 4'b0010}` | `{ptr[2:0], mod[2:0], 3'b010}` | `{ptr[2:0], mod[2:0], 2'b01}` | `EA = ptr`; 随后 `ptr += m[mod]` |
| 1D 立即数后自增 `[$ptr], $imm` | `{ptr[2:0], imm[6:0], 3'b110}` (`7b`) | `{ptr[2:0], imm[3:0], 2'b01}` (`4b`) | 不支持 | 同变址缩放：`EA = ptr`; `ptr += imm * scale` |
| 2D 后自增 `.2d [$ptr], $d` | `{ptr[2:0], mod[2:0], 3'b110, 4'b0010}` | `{ptr[2:0], mod[2:0], 3'b110}` | `{ptr[2:0], mod[2:0], 2'b10}` | `d0..d7` (`mod=0..7`)，见 §5.1.2 伪代码 |
| 3D 后自增 `.3d [$ptr], $d` | `{ptr[2:0], 1'b0, mod[1:0], 3'b000, 4'b0010}` | `{ptr[2:0], 1'b0, mod[1:0], 3'b000}` | `{ptr[2:0], 1'b0, mod[1:0], 2'b11}` | `d0..d3` (`mod=0..3`)，见 §5.1.2 伪代码 |
| 栈帧偏移 `[sp, $imm]` | `{imm[11:0], 1'b1}` (`12b`) | 不支持 | 不支持 | 标量 `imm12x4`(`×4`); `q` 掩码 `imm12x16_neg`(`-65536..-16`); 256b `imm12x32_neg`(`-131072..-32`) |

> [!NOTE]
> 除栈指针负偏移（`imm12x32_neg` / `imm12x16_neg`，负区间编码）外，变址与后自增立即数均为二补数有符号数，乘以访问粒度：8/16-bit 子字不缩放（按 `simm3`/`simm4` 编码），32-bit 标量 ×4，128-bit `q` ×16，256-bit 向量 ×32（`vst.128` 共用 `ag_all`，也按 ×32）。

### 5.1.2 1D / 2D / 3D 硬件 AGU 确定性伪代码

软件通常在进入循环前置 `dc[k] = 0`，并保证 `0 <= dc[k] <= dn[k]`。指针 `p` 与步长 `dj`/`m` 均以字节为单位。

```c
// 所有地址与步长算术均在 20-bit 环 (mod 2^20) 上执行；规范初值要求 0 <= dc <= dn
uint20_t agu_step_2d(uint20_t &p, uint20_t m, uint20_t dn, uint20_t dj, uint20_t &dc) {
    uint20_t ea = p;
    if (dc == dn) {         // 计满 dn 后归零并执行外层出口跳步 (每维共访问 dn + 1 次)
        p  = (p + m)  & 0xFFFFFu;
        dc = 0;
    } else {                // 第 1 维行内常规步进
        p  = (p + dj) & 0xFFFFFu;
        dc = (dc + 1) & 0xFFFFFu;
    }
    return ea;
}

uint20_t agu_step_3d(uint20_t &p, int k /* 0..3 */) {
    uint20_t ea = p;
    if (DC[k] != DN[k]) {               // Dim-1 内层步进
        p     = (p + DJ[k]) & 0xFFFFFu;
        DC[k] = (DC[k] + 1) & 0xFFFFFu;
    } else {
        DC[k] = 0;
        if (DC[k + 4] != DN[k + 4]) {   // Dim-2 平面内折行 (使用 dj[k+4]!)
            p         = (p + DJ[k + 4]) & 0xFFFFFu;
            DC[k + 4] = (DC[k + 4] + 1) & 0xFFFFFu;
        } else {                        // Dim-3 跨平面回绕 (使用 m[k]; m[k+4] 闲置!)
            p         = (p + M[k]) & 0xFFFFFu;
            DC[k + 4] = 0;
        }
    }
    return ea;
}
```
*(注：架构要求初值满足 `0 <= dc <= dn`；`dc > dn` 时行为未定义。)*

---

## 5.2 指针运算

只需步进指针而不访存时，使用单周期指针指令：`lda`/`ldb`/`st` 槽分别为 `padda`/`paddb`/`padds`，按 1D/2D/3D 规则更新 `p0..p7`。栈指针 `sp` 按 32B 步进，仅有 `padda [sp], #imm` 和 `paddb [sp], #imm`，没有 `padds [sp]`。

```text
Slot: lda / st (21-bit) | Format: AIE2_lda_ptr_inc / AIE2_st_ptr_inc
 20                                                2 1     0
+---------------------------------------------------+-------+
|               ag_standalone [18:0]                | 10/01 |
+---------------------------------------------------+-------+
                         19b                           2b
```

```text
Slot: ldb (16-bit) | Format: AIE2_ldb_ptr_inc_inst_ldb
 15                                                        0
+-----------------------------------------------------------+
|                   agb_standalone [15:0]                   |
+-----------------------------------------------------------+
                             16b
```

各寻址变体的 `ag_standalone`（19b，`lda` 低 2 位为 `10`、`st` 低 2 位为 `01`）与 `agb_standalone`（16b，`ldb` 槽）逐位编码对照如下：

| 完整助记符与语法 | `ag_standalone[18:0]`（`padda` / `padds`） | `agb_standalone[15:0]`（`paddb`） | 语义说明 |
|---|---|---|---|
| `padda` / `paddb` / `padds` `[$ptr], $mod` | `{ptr[2:0], mod[2:0], 3'b010, 4'bxxxx, 2'b11, 2'bxx, 2'b01}` | `{ptr[2:0], mod[2:0], 3'b010, 2'b11, 3'bxxx, 2'b01}` | `ptr += m[mod]` |
| `padda` / `paddb` / `padds` `[$ptr], $imm` | `{ptr[2:0], imm10[9:0], 2'b11, 2'bxx, 2'b11}` (`imm10x4`) | `{ptr[2:0], imm9[8:3], 2'b11, imm9[2:0], 2'b10}` (`imm9x4`) | `ptr += imm * 4` |
| `padda [sp], $imm` / `paddb [sp], $imm` | 仅 `padda`: `{imm13[12:0], 2'b11, 2'bxx, 2'b10}` (`imm13x32`) | `{imm12[11:3], 2'b11, imm12[2:0], 2'b00}` (`imm12x32`) | `sp += imm * 32`（无 `padds [sp]`） |
| `padda.2d` / `paddb.2d` / `padds.2d` `[$ptr], $d` | `{ptr[2:0], mod[2:0], 3'b110, 4'bxxxx, 2'b11, 2'bxx, 2'b01}` | `{ptr[2:0], mod[2:0], 5'b10011, 3'bxxx, 2'b01}` | 执行 `agu_step_2d(ptr, d)` |
| `padda.3d` / `paddb.3d` / `padds.3d` `[$ptr], $d` | `{ptr[2:0], 1'b0, mod[1:0], 3'b000, 4'bxxxx, 2'b11, 2'bxx, 2'b01}` | `{ptr[2:0], 1'b0, mod[1:0], 5'b11011, 3'bxxx, 2'b01}` | 执行 `agu_step_3d(ptr, d)` |

---

## 5.3 标量与掩码访存

### 5.3.1 槽内逐 bit 二进制编码

```text
Slot: lda / st (21-bit) | Format: AIE2_dms_lda_inst_lda (lsb=1) / dms_sts_inst_st (lsb=0)
 20                                8 7              1   0
+-----------------------------------+----------------+---+
|           ag_all [12:0]           | mLdaScl/mSclSt |1/0|
+-----------------------------------+----------------+---+
                 13b                        7b        1b
```

```text
Slot: lda (21-bit) | Format: AIE2_dmhb_lda_inst_lda (LDA.{s8,u8,s16,u16})
 20                  12 11   10 9   8 7         3 2     0
+----------------------+-------+-----+-----------+-------+
|   ag_nospill [8:0]   |op[1:0]| 0 0 | mRa [4:0] |  111  |
+----------------------+-------+-----+-----------+-------+
           9b             2b     2b       5b        3b
```

```text
Slot: lda (21-bit) | Format: AIE2_dmhb_sts_inst_lda (ST.{s8,s16} — Read-Modify-Write in LDA Slot!)
 20                  12  11  10     8 7         3 2     0
+----------------------+----+--------+-----------+-------+
|   ag_nospill [8:0]   | op |  100   | mRv [4:0] |  000  |
+----------------------+----+--------+-----------+-------+
           9b            1b     3b        5b        3b
```

```text
Slot: lda / st (21-bit) | Format: Mask Load (dmv_lda_q) & Mask Store (dmv_sts_q)
 20                                8 7    6 5          1   0
+-----------------------------------+-------+------------+---+
|           ag_all [12:0]           | q[1:0]| 00001/10101|1/0|
+-----------------------------------+-------+------------+---+
                 13b                   2b         5b      1b
```

```text
Slot: lda / st (21-bit) | Format: Tile Memory-Map LDA.TM (Row 1) & ST.TM (Row 2)
 20    18 17           12 11     8 7         3 2     0
+--------+---------------+--------+-----------+-------+
|ptr[2:0]|    000000     |  1110  | dst [4:0] |  000  |
+--------+---------------+--------+-----------+-------+
    3b          6b           4b        5b        3b
 20    18 17           12 11     8 7            1   0
+--------+---------------+--------+--------------+---+
|ptr[2:0]|    100111     |  1000  | mSclSt [6:0] | 0 |
+--------+---------------+--------+--------------+---+
    3b          6b           4b          7b       1b
```

### 5.3.2 标量与掩码访存指令变体汇总表

| 助记符家族 | 所属槽 | 操作码参数 | 目的/源寄存器 | 寻址集 | 延迟 / 访存级 | 精确行为说明 |
|---|---|---|---|---|---|---|
| `lda[.2d/.3d] $dst, ...` | `lda` | `lsb = 1` | `OP_mLdaScl` (`r/p/m/dj/dn/dc/lr`) | `ag_all` (全 7 种) | `7 拍` / `E5 读` | 4B 对齐读取 32-bit（写入 20b 寄存器时取低 20 位） |
| `lda[.2d/.3d].{s8,u8,s16,u16}` | `lda` | `op=00(s8),01(u8),10(s16),11(u16)` | `$mRa ∈ eR` (`r0..31`) | `ag_nospill` (6 种) | `7 拍` / `E5 读` | 字节/半字读取并符号扩展或零扩展至 32-bit `mRa` |
| `lda.tm $dst, [$ptr]` | `lda` | `[11:8]=1110, [2:0]=000` | `$dst ∈ eR` | 仅 `[$ptr]` | `7 拍` | 读本 Tile 存储映射寄存器（TM 窗口，`$ptr` 自 `0x80000` 起，偏移即寄存器地址，见 §1.2.1）。访问前须将本 Tile 的 `Core_Processor_Bus`（`0x32038`）bit 0 置 1，否则核心停在该指令 |
| `lda[.2d/.3d] $q, ...` | `lda` | `[5:0] = 000011` | `q0..q3` (128-bit) | `ag_all` (`×16B`) | `7 拍` / `E5 读` | 16B 对齐加载 128-bit 稀疏掩码至 `q0..q3` |
| `st[.2d/.3d] $src, ...` | `st` | `lsb = 0` | `OP_mSclSt` | `ag_all` (全 7 种) | `1 拍读` / `E5 写` | 4B 对齐写出 32-bit 标量或零扩展后的 20-bit 指针/修饰符 |
| `st[.2d/.3d].{s8,s16}` `$mRv, ...` | `lda` | `op=0/1` | `$mRv ∈ eR` | `ag_nospill` | `E7` 读 `r` / 访存级 `E5` 读、`E11` 写 | 占 `lda` 槽；读改写同一 32-bit 字中的低 8/16b 所在字节，保留其他字节（实测）。发射窗口约束见 §3.4.2 第 4 条 |
| `st.tm $src, [$ptr]` | `st` | `[17:8]=100111_1000` | `mSclSt` | 仅 `[$ptr]` | `E1` 读源 | 写本 Tile 存储映射寄存器（TM 窗口，同上）；与 `lda.tm` 不得同包；与 `lda.tm` 使用同一条处理器总线 |
| `st[.2d/.3d] $q, ...` | `st` | `[5:0] = 101010` | `q0..q3` (128-bit) | `ag_all` (`×16B`) | `E2 读 q` / `E5 写` | 16B 对齐写出 128-bit 掩码寄存器 |

**TM 窗口的访问前提。** `lda.tm` 与 `st.tm` 经核心处理器总线访问 TM 窗口，该总线由本 Tile 的 `Core_Processor_Bus` 寄存器（`0x32038`，bit 0 为使能，复位值 0）控制。实测：该位为 0 时，核心停在 `lda.tm` 处，其后的指令不再执行；仅将目标 Tile 的该位置 1，同一程序即正常完成且读回正确。`st.tm` 在该位为 0 时的行为未测。

---

## 5.4 向量访存

### 5.4.1 槽内逐 bit 二进制编码

256-bit `w`、256-bit `am` 和 128-bit 向量访存的位域如下。

```text
Slot: lda / st (21-bit) | Format: VLDA $w (opc=111) / VST $w (opc=111) / VST.128 $w (opc=011)
 20                                8 7                         3 2     0
+-----------------------------------+---------------------------+-------+
|           ag_all [12:0]           |        w_reg [4:0]        |111/011|
+-----------------------------------+---------------------------+-------+
                 13b                             5b                3b
```

```text
Slot: lda / st (21-bit) | Format: VLDA $am (lsb=10) / VST $am (lsb=01)
 20                                8 7                         2 1     0
+-----------------------------------+---------------------------+-------+
|           ag_all [12:0]           |        am_reg [5:0]       | 10/01 |
+-----------------------------------+---------------------------+-------+
                 13b                             6b                2b
```

```text
Slot: lda (21-bit) | Format: AIE2_dmv_lda_w_ptr_inst_lda (VLDA.128 $w, [$ptr])
 20    18 17                      8 7           3 2     0
+--------+-------------------------+-------------+-------+
|ptr[2:0]|       1000000000        |  dst [4:0]  |  111  |
+--------+-------------------------+-------------+-------+
    3b               10b                 5b         3b
```

```text
Slot: ldb (16-bit) | Format: AIE2_dmw_ldb_inst_ldb (VLDB 256-bit)
 15                     7 6           2 1   0
+------------------------+-------------+-----+
|    ag_nospill [8:0]    |  dst [4:0]  | 0 1 |
+------------------------+-------------+-----+
            9b                 5b        2b
```

```text
Slot: ldb (16-bit) | Format: AIE2_dmv_ldb_ptr_inst_ldb (VLDB.128)
 15                   8   7   6           2 1   0
+----------------------+-----+-------------+-----+
|   ag_no_imm [7:0]    |  0  |  dst [4:0]  | 1 1 |
+----------------------+-----+-------------+-----+
           8b            1b        5b        2b
```

### 5.4.2 行为语义与对齐约束对比

| 助记符家族 | 所属槽 | 传输宽度 | 寄存器集 | 寻址子集 | 延迟 | 关键对齐与高半清零/保持行为 |
|---|---|---:|---|---|---:|---|
| `vlda[.2d/.3d] $w, ...` | `lda` | 256-bit | `wl0..11, wh0..11` | `ag_all` (`×32B`) | 7 拍 | 强制 32B 对齐（低 5 位地址硬件忽略） |
| `vlda[.2d/.3d] $am, ...` | `lda` | 256-bit | `amll0..amhh8` (36 个) | `ag_all` (`×32B`) | 7 拍 | 强制 32B 对齐，直接载入累加器 256b 切片 |
| `vlda.128 $w, [$ptr]` | `lda` | 128-bit | `wl0..11, wh0..11` | 仅 `[$ptr]` | 7 拍 | 16B 对齐，载入 128b 至目标 `w` 的低 128 位 `[127:0]` |
| `vldb[.2d/.3d] $w, ...` | `ldb` | 256-bit | `wl0..11, wh0..11` | `ag_nospill` (`×32B`) | 7 拍 | 32B 对齐；与 `vlda` 并发时读带宽 64 B/cycle |
| `vldb[.2d/.3d].128 $w, ...` | `ldb` | 128-bit | `wl0..11, wh0..11` | `ag_no_imm` | 7 拍 | 16B 对齐加载低 128 位 |
| `vst[.2d/.3d] $w, ...` | `st` | 256-bit | `wl0..11, wh0..11` | `ag_all` (`×32B`) | `E5 写` | 32B 对齐写出 256-bit 向量 |
| `vst[.2d/.3d] $am, ...` | `st` | 256-bit | `amll0..amhh8` | `ag_all` (`×32B`) | `E5 写` | 32B 对齐写出 256-bit 累加器切片 |
| `vst[.2d/.3d].128 $w, ...` | `st` | 128-bit | `wl0..11, wh0..11` | `ag_all` (`×32B`) | `E5 写` | 16B 对齐，写出 `$w[127:0]`；立即数仍按 32B 缩放 |

---

## 5.5 收集、解包与稀疏加载

### 5.5.1 槽内逐 bit 二进制编码

```text
Slot: ldb (16-bit) | Format: AIE2_dmv_ldb_4x_inst_ldb (VLDB.4X Sub-table Gather)
 15         11  10  9     8   7   6           2 1   0
+-------------+----+-------+-----+-------------+-----+
|  src [4:0]  |off |sz[1:0]|  1  |  dst [4:0]  | 1 1 |
+-------------+----+-------+-----+-------------+-----+
      5b        1b    2b     1b        5b        2b
```

```text
Slot: ldb (16-bit) | Format: AIE2_dmw_ldb_unpack_inst_ldb (VLDB.UNPACK)
 15                   8   7   6         3   2    1   0
+----------------------+-----+-----------+-----+---+---+
|   ag_no_imm [7:0]    |  1  | dst [3:0] | sgn |sz | 0 |
+----------------------+-----+-----------+-----+---+---+
           8b            1b       4b       1b   1b  1b
```

```text
Slot: ldb (16-bit) | Format: VLDB.COMPR (Row 1, smode=00) & VLDB.SPARSE (Row 2, smode=01/10/11)
 15    13 12   11 10     9 8     7 6                   2 1   0
+--------+-------+--------+-------+---------------------+-----+
|ptr[2:0]|op[1:0]|   00   |  10   |      dst [4:0]      | 0 0 |
+--------+-------+--------+-------+---------------------+-----+
    3b       2b      2b      2b             5b            2b
 15    13 12   11 10     9 8             5 4           2 1   0
+--------+-------+--------+---------------+-------------+-----+
|ptr[2:0]|op[1:0]| smode  |     1000      |  dst [2:0]  | 0 0 |
+--------+-------+--------+---------------+-------------+-----+
    3b       2b      2b          4b             3b        2b
```

`reset`/`fill` 没有目的寄存器，`dst` 字段固定为 `0`。

### 5.5.2 变体与语义表

| 助记符家族 | 关键位编码 | 寄存器操作数 | 隐式控制/状态 | 延迟 | 精确硬件行为 |
|---|---|---|---|---:|---|
| `vldb.4x{16,32,64}.{lo,hi} $dst, $src` | `sz=00(16b),01(32b),10(64b)`; `off=0(lo),1(hi)` | `$dst, $src ∈ wl/wh` | 不得与 `lda` 槽访存同包（§3.4.2） | 7 拍 | 取 `$src` 低/高 4 个地址，依次拼接 4 个 8B 块：第 `k` 块取自 `addr & ~15` 所在 16B 行，行内偏移 `8*(k&1) + ((addr>>1) & (8-elemB))`，跨出该 16B 行部分补零 |
| `vldb[.2d/.3d].unpack.s8.s4` | `sgn=1, sz=0` | `$dst ∈ x0..11` | — | 7 拍 | 从内存读 32B（64×`int4`），逐元素有符号扩展为 64×`int8` 写入 512b `$dst` |
| `vldb[.2d/.3d].unpack.s16.s8` | `sgn=1, sz=1` | `$dst ∈ x0..11` | — | 7 拍 | 从内存读 32B（32×`int8`），逐元素有符号扩展为 32×`int16` 写入 512b `$dst` |
| `vldb[.2d/.3d].unpack.d8.d4` | `sgn=0, sz=0` | `$dst ∈ x0..11` | 读 `crUnpackSign` (`E7`) | 7 拍 | 按 `crUnpackSign`（`1`=有符号，`0`=零扩展）将 64×`4b` 解包为 64×`8b` |
| `vldb[.2d/.3d].unpack.d16.d8` | `sgn=0, sz=1` | `$dst ∈ x0..11` | 读 `crUnpackSign` (`E7`) | 7 拍 | 按 `crUnpackSign` 将 32×`8b` 解包为 32×`16b` |
| `vldb.compr.{reset,fill} [$ptr]` | `smode=00`, `op=10(reset),00(fill)` | `$ptr ∈ p0..7` | 读写 `dp` (`E6`) | 6 拍 | 从 `$ptr & ~31` 预取 32B 入解压缓冲（缓冲未满时 `$ptr += 32`）；`reset` 清空 FIFO、置 `dp = orig_ptr` 并丢弃首行低 `orig_ptr & 31` 字节 |
| `vldb.compr.{peek,pop} $w, [$ptr]` | `smode=00`, `op=11(peek),01(pop)` | `$w ∈ wl/wh` | 写 `srCompr_uf`, `dp` | 7 拍 | 同样尝试从 `$ptr` 补充 32B（未满时 `$ptr += 32`）；按 32b 掩码解压产出 32B（`peek` 保持 `dp`；`pop` 推进 `dp += (4 + popcnt(mask) + 3) & ~3`，发射前余量不足置 `srCompr_uf`） |
| `vldb.sparse.{reset,fill}.{4,8,16} [$ptr]` | `smode=01(4b),10(8b),11(16b)`; `op=10/00` | `$ptr ∈ p0..7` | 读写 `dp`, `srSparse_of` | 6 拍 | 同上初始化/预取 32B 入解压缓冲（未满时 `$ptr += 32`），面向 2:4 稀疏流 |
| `vldb.sparse.{peek,pop}.{4,8,16} $qw, [$ptr]` | `smode=01/10/11`, `op=11/01` | `$qw ∈ qwl0..3, qwh0..3` | 写 `srSparse_of, srCompr_uf, dp` | 7 拍 | 尝试补充 32B 后解析 64b 掩码 + 非零数据装入 320b `qwl/qwh`（`pop` 推进 `dp += (8 + popcnt(mask) + 3) & ~3`；4 选 >2 置 `srSparse_of`；`.16` 每元素占 2 位掩码） |

压缩与稀疏加载的软件可见规则是：`reset` 之后，须先用 `fill`（及 `reset` 自身的预取）让缓冲中有足够数据，`peek`/`pop` 才能产出有效结果；发射前缓冲余量不足时置 `srCompr_uf`；`dp` 按上表公式推进。[UG1583](https://download.amd.com/docnav/aiengine/xilinx2026_2/aiengine_ml_intrinsics/intrinsics/group__intr__compressed__load.html) 给出的初始化流程是 `reset` 后再发 4～5 次 `fill`。

> [!NOTE]
> 实现说明（非规范性）：解压缓冲容量是实现参数，公开文档没有给出。8845HS 实测：从同一对齐地址连续发射 `fill`，缓冲中积累到 320 B 后停止预取（`$ptr` 不再前进），腾出一个 32 B 块后恢复。参考模型按 320 B 建模。软件不应依赖该容量。

---

## 5.6 访存中的精度转换

### 5.6.1 槽内逐 bit 二进制编码

```text
Slot: lda (21-bit) | Format: AIE2_dmw_lda_ups_w2b_inst_lda (VLDA.UPS -> 512b BM)
 20                  12 11     10   9    8   7           3 2     0
+----------------------+---------+----+-----+-------------+-------+
|   ag_nospill [8:0]   |shft[1:0]| md | sgn |  dst [4:0]  |  100  |
+----------------------+---------+----+-----+-------------+-------+
           9b              2b      1b   1b        5b         3b
```

```text
Slot: lda (21-bit) | Format: AIE2_dmw_lda_ups_w2c_inst_lda (VLDA.UPS -> 1024b CM)
 20                  12 11     10   9    8   7         4   3   2     0
+----------------------+---------+----+-----+-----------+-----+-------+
|   ag_nospill [8:0]   |shft[1:0]| md |  1  | dst [3:0] | sgn |  000  |
+----------------------+---------+----+-----+-----------+-----+-------+
           9b              2b      1b   1b       4b       1b     3b
```

```text
Slot: lda / st (21-bit) | Format: VLDA.CONV.FP32.BF16 (lda) & VST.CONV.BF16.FP32 (st)
 20                  12  11  10     8 7           3 2     0
+----------------------+----+--------+-------------+-------+
|   ag_nospill [8:0]   | 0  |010/100 |   bm [4:0]  |000/111|
+----------------------+----+--------+-------------+-------+
           9b            1b     3b         5b         3b
```

```text
Slot: st (21-bit) | Format: AIE2_dmw_sts_srs_inst_st (VST.SRS from CM or BM)
 20                  12 11     10   9    8   7                 2   1   0
+----------------------+---------+----+-----+-------------------+---+---+
|   ag_nospill [8:0]   |shft[1:0]| md | sgn | {cm4,00}/{bm5,1}  | 1 | 0 |
+----------------------+---------+----+-----+-------------------+---+---+
           9b              2b      1b   1b           6b          1b  1b
```

```text
Slot: st (21-bit) | Format: AIE2_dmw_sts_pack_inst_st (VST.PACK)
 20                  12  11  10  9   8 7         4 3     1   0
+----------------------+----+---+-----+-----------+-------+---+
|   ag_nospill [8:0]   |sgn |sz | 0 0 | src [3:0] |  101  | 0 |
+----------------------+----+---+-----+-----------+-------+---+
           9b            1b  1b   2b       4b        3b    1b
```

### 5.6.2 在线 `UPS` / `SRS` / `PACK` / `CONV` 变体与伪代码

以下指令均支持 `ag_nospill` 的 6 种寻址形式（`[$ptr, $imm]`、`[$ptr, $dj]`、`[$ptr], $mod`、`[$ptr], $imm`、`.2d`、`.3d`）：

| 助记符家族 | 槽位 | `(md, sgn)` | 寄存器端 ↔ 内存端 | 关联控制 / 状态寄存器 | 延迟 / 访存级 |
|---|---|---:|---|---|---|
| `vlda[.2d/.3d].ups.s32.{d8,s8}` | `lda` | `(0, 0/1)` | `$dst ∈ cm0..8` (`v32acc32`) ← `32×i8/u8` | `crSat`, `crUPSSign`(`d8`), 写 `srUPS_of` | `9 拍` / `E5 读` |
| `vlda[.2d/.3d].ups.s64.{d16,s16}` | `lda` | `(1, 0/1)` | `$dst ∈ cm0..8` (`v16acc64`) ← `16×i16/u16` | `crSat`, `crUPSSign`(`d16`), 写 `srUPS_of` | `9 拍` / `E5 读` |
| `vlda[.2d/.3d].ups.s32.{d16,s16}` | `lda` | `(0, 0/1)` | `$dst ∈ bml0..bmh8` (`v16acc32`) ← `16×i16/u16` | `crSat`, `crUPSSign`(`d16`), 写 `srUPS_of` | `9 拍` / `E5 读` |
| `vlda[.2d/.3d].ups.s64.{d32,s32}` | `lda` | `(1, 0/1)` | `$dst ∈ bml0..bmh8` (`v8acc64`) ← `8×i32/u32` | `crSat`, `crUPSSign`(`d32`), 写 `srUPS_of` | `9 拍` / `E5 读` |
| `vlda[.2d/.3d].conv.fp32.bf16` | `lda` | `010 / 000` | `$dst ∈ bml0..bmh8` (`16×fp32`) ← `16×bf16` | —（左移 16 位补零，得 FP32） | `7 拍` / `E5 读` |
| `vst[.2d/.3d].srs.{d8,s8}.s32` | `st` | `(0, 0/1)` | `$src ∈ cm0..8` (`v32acc32`) → `32×i8/u8` | `crRnd, crSat, crSRSSign`(`d8`), 写 `srSRS_of` | 访存级 `E7`（写） |
| `vst[.2d/.3d].srs.{d16,s16}.s64` | `st` | `(1, 0/1)` | `$src ∈ cm0..8` (`v16acc64`) → `16×i16/u16` | `crRnd, crSat, crSRSSign`(`d16`), 写 `srSRS_of` | 访存级 `E7`（写） |
| `vst[.2d/.3d].srs.{d16,s16}.s32` | `st` | `(0, 0/1)` | `$src ∈ bm0..8` (`v16acc32`) → `16×i16/u16` | `crRnd, crSat, crSRSSign`(`d16`), 写 `srSRS_of` | 访存级 `E7`（写） |
| `vst[.2d/.3d].srs.{d32,s32}.s64` | `st` | `(1, 0/1)` | `$src ∈ bm0..8` (`v8acc64`) → `8×i32/u32` | `crRnd, crSat, crSRSSign`(`d32`), 写 `srSRS_of` | 访存级 `E7`（写） |
| `vst[.2d/.3d].conv.bf16.fp32` | `st` | `100 / 111` | `$src ∈ bm0..8` (`16×fp32`) → `16×bf16` | `crRnd, crF2FMask`, 写 `srF2FFlags` | 访存级 `E7`（写） |
| `vst[.2d/.3d].pack.{d4.d8, s4.s8}` | `st` | `sz=0, sgn=0/1` | `$src ∈ x0..11` (`64×i8`) → `64×i4/u4` (32B) | `crSat`, `crPackSign`(`d4`) | 访存级 `E5`（写） |
| `vst[.2d/.3d].pack.{d8.d16, s8.s16}` | `st` | `sz=1, sgn=0/1` | `$src ∈ x0..11` (`32×i16`) → `32×i8/u8` (32B) | `crSat`, `crPackSign`(`d8`) | 访存级 `E5`（写） |

`SRS` 通道的公开有效移位范围为 `[-4, 59]`（移位寄存器低 6 位编码 `60..63` 对应左移 `4..1` 位，`0..59` 对应右移；`-4..-2` 档位仅保证无饱和截断或饱和至零模式，通用饱和应使用 `>= -1` 档位，参见 [UG1583](https://download.amd.com/docnav/aiengine/xilinx2026_2/aiengine_ml_intrinsics/intrinsics/index.html)）：

```c
// VST.SRS 逐通道确定性行为伪代码 (以 vst.srs.d8.s32 $cm, $shft, [$ptr] 为例)
bool out_signed = (sgn == 1) ? true : (crSRSSign != 0);
int  s = S[shft] & 0x3F;
bool any_ovf = false;
for (int lane = 0; lane < 32; ++lane) {
    int64_t acc_val = CM[src].lane_s32[lane];
    int64_t shifted = (s >= 60) ? (acc_val << (64 - s)) : RoundSRS(acc_val, s, crRnd);
    auto [clamped, ovf] = SatSRS(shifted, /*width=*/8, out_signed, crSat);
    Mem[EA + lane, 1] = (uint8_t)clamped;
    any_ovf |= ovf;
}
srSRS_of |= (any_ovf ? 1 : 0); // 黏滞置位（即使 crSat==0 越界亦置 1），访存级 E7 写出 32B
```
