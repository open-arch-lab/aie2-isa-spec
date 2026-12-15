# 第 8 章：同步与流指令

AIE2 用机器指令完成片上同步与核间通信。`alu` 槽的 `acq` / `rel` 操作本地及相邻共 64 个 6-bit 计数型信号量锁（Semaphore Locks），用于乒乓缓冲（Ping-Pong Buffer）的生产者—消费者同步；`lda` / `st` 槽的 `SCD` / `MCD` 提供每拍 512-bit 的核间级联通路；`SS` / `MS` 指令族读写 32-bit AXI-Stream 交换网，并由硬件拼装分组交换包头（Packet Header）。

---

## 8.1 锁

每个 Compute Tile 本地东侧存储模块有 16 个 6-bit 无符号计数型信号量（取值 `0 .. 63`）。指令中的 6-bit 锁号 `id ∈ [0, 63]` 按每组 16 个寻址南（`0..15`）、西（`16..31`）、北（`32..47`）和本地东侧（`48..63`）最多 4 个存储模块的锁，方向顺序与数据存储地址窗口相同（§1.2.1）。阵列边界 Tile 缺失方向的锁号不可用（[AM020](https://docs.amd.com/r/en-US/am020-versal-aie-ml) 第 19–20 页）。

### 8.1.1 槽内逐 bit 二进制编码（20-bit `ALU` 槽）

```text
Slot: alu (20-bit) | Format: AIE2_acquire / release[_cond]_inst_alu
 19            13  12  11    10 9         5 4       1   0
+----------------+----+--------+-----------+---------+---+
| mLockId [6:0]  | 0  |  mode  | mRy [4:0] |  0010   | 0 |
+----------------+----+--------+-----------+---------+---+
        7b         1b     2b        5b         4b      1b
```

7-bit 字段 `mLockId[6:0]` 有两种形式：

- 立即数锁号（`AIE2_mLockId_imm`）：`mLockId = { id[5:0], 1'b0 }`（6-bit 无符号立即数 `0 .. 63`）。
- 寄存器锁号（`AIE2_mLockId_reg`）：`mLockId = { mRx[4:0], 1'bx, 1'b1 }`（取通用寄存器 `$mRx` 的低 6 位；`[14]` 是真正的无关位，工具链写 `0`）。

### 8.1.2 获取/释放原语编码与语义

| 助记符与语法 | `mode[1:0]` | 隐式寄存器 | 执行级 | 语义（`L` 为锁当前值，`$mRy` 为请求/增量） |
|---|---:|---|---|---|
| `acq $id/$mRx, $mRy` | `0b01` | — | `E2..E5` | 取有符号 `v = SInt(mRy[6:0])`：若 `v >= 0`（`acquire_equal`），阻塞至 `L == v`，不修改 `L`；若 `v < 0`（`acquire_greater_equal`），阻塞至 `L >= -v` 并原子扣减 `L -= (-v)` |
| `acq.cond $id/$mRx, $mRy, r26` | `0b11` | 读 `r26` | `E2..E5` | 条件获取：`r26 != 0` 时执行 `acq`；`r26 == 0` 时为空操作 |
| `rel $id/$mRx, $mRy` | `0b00` | — | `E2..E5` | 向锁模块提交有符号修正量 `delta = SInt(mRy[6:0])`：`L = (L + delta) & 0x3F`（`L + delta > 63` 或 `< 0` 时置位 `Locks_Overflow` / `Locks_Underflow`，见 [AM025](https://docs.amd.com/r/en-US/am025-versal-aie-ml-register-reference)） |
| `rel.cond $id/$mRx, $mRy, r26` | `0b10` | 读 `r26` | `E2..E5` | 条件释放：`r26 != 0` 时执行 `rel(id, mRy)`；`r26 == 0` 时不修改锁 |

锁值的合法范围与边界行为：

1. `acq` 的 `v` 取 `mRy` 低 7 位的有符号值，范围 `[-64, 63]`。`v` 在 `[0, 63]` 为相等获取；`v` 在 `[-63, -1]` 为大于等于获取。`v = -64` 要求 `L >= 64`，6-bit 锁值永远无法满足：实测核心一直等待，锁值不变（锁值为 0 与 63 时都如此）。`mRy` 大于 63 时同样只取低 7 位：64 即 −64，65 即 −63，127 即 −1，128 即 0。
2. `rel` 的 `delta` 同样取 7 位有符号值，结果按模 64 回卷并置上溢/下溢状态。实测：锁值 5 时，`rel +63` 得 4 并置溢出；`rel +64`（即 −64）得 5 并置下溢；`rel +65`（即 −63）得 6 并置下溢；`rel +127`（即 −1）得 4，不置状态位。`±1` 的回卷与状态位也已验证。
3. `acq`/`rel` 在 `E2..E5` 执行；与流指令的最小间隔见 §3.4.2 第 5 条。
4. 锁指令不对访存排序。`acq` 返回之后 3 个包内发射的访存可能在锁获取生效之前执行，此后的访存应与 `acq` 相隔至少 4 个包；`rel` 也不等待此前的存储完成，存储到 `rel` 需按存储类型相隔 4（`st`）、6（`vst.srs`）、10（`st.s8`）个包。这些是编译器使用的保守间隔，实测不与之矛盾，细节见 §3.4.2 第 6 条。实测：`st.s16`（相邻 Tile 的核心获取锁后读）与 `vst.conv.bf16.fp32`（MM2S DMA 获取锁后读）在相隔 1～12 个包执行 `rel` 时，读到的都是新值，相隔 1 个包已足够；先 `rel`、再存储则读到旧值。手写汇编时，生产者—消费者惯用法中的“写 SRAM”“读 SRAM”须满足这些间隔。

```c
// AIE2 6-bit Semaphore Lock 经典生产者-消费者双缓冲同步惯用法:
// 初始化: Lock_Empty (id=0) = 2 (两块空缓冲区可用), Lock_Full (id=1) = 0 (无就绪数据)
// 生产者: acq(0, -1) [acquire_greater_equal(0,1): 等待 L>=1 并减1] -> 写 SRAM -> rel(1, +1)
// 消费者: acq(1, -1) [acquire_greater_equal(1,1): 等待 L>=1 并减1] -> 读 SRAM -> rel(0, +1)
void exec_acq(uint6_t lock_id, int32_t val_reg, bool is_cond, uint32_t r26_val) {
    if (is_cond && r26_val == 0) return;
    int v = SExt(val_reg & 0x7F, 32); // 负数 -k 对应 acquire_greater_equal(k)；非负数 k 对应 acquire_equal(k)
    if (v < 0) {
        wait_until(Lock[lock_id] >= (uint32_t)(-v));
        Lock[lock_id] -= (uint32_t)(-v);
    } else {
        wait_until(Lock[lock_id] == (uint32_t)v); // 相等匹配检查，不修改锁计数值
    }
}
```

---

## 8.2 Cascade 流

相邻 Compute Tile 之间有 512-bit 单向级联通路，方向为西→东（West → East）和北→南（North → South），在阵列边缘终止；除水平级联外还有垂直级联，方向由存储映射配置寄存器选择（[AM020](https://docs.amd.com/r/en-US/am020-versal-aie-ml) 第 24 页）。上游核的主端口 `MCD` 经可配置多路器接到下游核的从端口 `SCD`。通路带有限深度的缓冲：缓冲满且 `crMCDEn == 1` 时 `vmov MCD` 停顿；缓冲空且 `crSCDEn == 1` 时 `vmov SCD` 停顿。

> [!NOTE]
> 实现说明（非规范性）：AM020 第 24、67 页写输入、输出两端各有一个两级 512-bit FIFO，两个核之间“最多可存 4 个值”。8845HS 实测：接收端暂停读取时，发送端前两次 `vmov MCD` 入队，第三次停顿超过 128 拍，恢复后 8 个字按序到达。官方容量与实测值的差异尚未解释。软件不应依赖缓冲容量。

### 8.2.1 槽内逐 bit 二进制编码

```text
Slot: lda (21-bit) | Format: AIE2_mv_scd_inst_lda (VMOV $dst, SCD — 512b Read)
 20                     10 9   8 7              2 1   0
+-------------------------+-----+----------------+-----+
|       00000000000       | 0 0 |   dst [5:0]    | 1 0 |
+-------------------------+-----+----------------+-----+
            11b             2b          6b         2b
```

```text
Slot: lda (21-bit) | Format: AIE2_mv_scdl_inst_lda (VMOV.LO / VMOV.HI $cm, SCD)
 20          15 14    12 11      8 7         4   3    2     0
+--------------+--------+---------+-----------+------+-------+
|    000000    |  111   |  0000   | dst [3:0] | hilo |  100  |
+--------------+--------+---------+-----------+------+-------+
       6b          3b       4b         4b        1b     3b
```

```text
Slot: st (21-bit) | Format: AIE2_mv_mcd_inst_st (VMOV MCD, $src — 512b Write)
 20      17 16        12 11      8 7              2   1   0
+----------+------------+---------+----------------+---+---+
|   0000   |   11111    |  0000   |   src [5:0]    | 1 | 0 |
+----------+------------+---------+----------------+---+---+
     4b          5b         4b            6b        1b  1b
```

### 8.2.2 Cascade 读写变体表

| 助记符与语法 | 槽 | 操作数 | 控制寄存器 | 延迟 | 行为 |
|---|---|---|---|---:|---|
| `vmov $dst, SCD` | `lda` | `$dst`: `OP_mMvBMXDst` (`bm0..8` 或 `x0..11`) | `crSCDEn` (`E5` 采样) | 7 拍 | `crSCDEn==1`：从 FIFO 弹出 512b 写入 `bm`/`x`；`crSCDEn==0`：写全 `0` |
| `vmov.lo $dst, SCD` | `lda` | `hilo = 0`, `$dst ∈ cm0..8` | `crSCDEn` (`E5` 采样) | 7 拍 | 512b 写入 `$dst` 低半 `bml`，高半 `bmh` 清零 |
| `vmov.hi $dst, SCD` | `lda` | `hilo = 1`, `$dst ∈ cm0..8` | `crSCDEn` (`E5` 采样) | 7 拍 | 512b 写入 `$dst` 高半 `bmh`，低半 `bml` 清零 |
| `vmov MCD, $src` | `st` | `$src`: `OP_mMvBMXDst` (`bm0..8` 或 `x0..11`) | `crMCDEn` (`E1` 采样) | `E1 读` | `crMCDEn==1`：`$src` 推入下游 FIFO；`crMCDEn==0`：丢弃 |

---

## 8.3 AXI-Stream

每个 Compute Tile 的核心连接本 Tile 的 AXI-Stream Switch，核心侧有从端口 `SS`（输入）和主端口 `MS`（输出），位宽 32-bit 加 1-bit `TLAST`。交换机支持静态电路交换，也支持分组交换：编译期为每跳交换机配置 `(packet_id, mask) → arbiter/master_port` 路由表，软件栈通常配成 XY 维序路径（见 [AM020](https://docs.amd.com/r/en-US/am020-versal-aie-ml) 第 23 页）。

### 8.3.1 槽内逐 bit 二进制编码

```text
Slot: lda (21-bit) | Format: AIE2_mv_ss2scl_inst_lda (MOV / MOV.NB $mRa, SS)
 20  19                       8 7           3 2     0
+---+--------------------------+-------------+-------+
|nb |       000000000110       |  mRa [4:0]  |  000  |
+---+--------------------------+-------------+-------+
 1b             12b                  5b         3b
```

```text
Slot: st (21-bit) | Format: AIE2_mv_scl2ms_inst_st (MOV[.NB][.TLAST] ms, $src[, r28])
 20    18  17  16  15    12 11     8 7              1   0
+--------+---+---+--------+--------+----------------+---+
|dst[2:0]| 0 | 0 |  0111  |  1000  |   src [6:0]    | 0 |
+--------+---+---+--------+--------+----------------+---+
    3b    1b  1b     4b       4b           7b        1b
```

```text
Slot: st (21-bit) | Format: MOV.PH (Row 1, lsb=100) & MOV.CPH (Row 2, lsb=000) Packet Header Write
 20    18 17     15 14       12 11     8 7         3 2     0
+--------+---------+-----------+--------+-----------+-------+
|dst[2:0]|   000   |pcktType3  |  0100  | id [4:0]  |  100  |
+--------+---------+-----------+--------+-----------+-------+
    3b       3b         3b         4b        5b        3b
 20    18 17     15 14 13 12 11 10    8 7         3 2     0
+--------+---------+-----+-----+-------+-----------+-------+
|dst[2:0]|addr[2:0]| op  | nw  |  100  | id [4:0]  |  000  |
+--------+---------+-----+-----+-------+-----------+-------+
    3b       3b      2b    2b     3b        5b        3b
```

### 8.3.2 `dst[2:0]` 编码与变体表

三条 `MS` 写指令（`mov ms`、`mov.ph ms`、`mov.cph ms`）的高 3 位 `dst[2:0]` 编码相同：

- `dst[2]`：`0` 为阻塞模式，流满时停顿；`1` 为非阻塞模式 `.nb`，流满时不停顿，在 `E3` 将是否写出成功写入 `srMS0`。
- `dst[1:0]`（`TLAST` 来源）：
  - `00`：`TLAST = 0`；
  - `01`：`TLAST = 1`（`.tlast` 后缀，表示包的最后一拍）；
  - `1x`：取隐式寄存器 `r28[0]` 作为 `TLAST`。

| 助记符 | 槽 | 操作数 | 状态更新 | 延迟 | 行为 |
|---|---|---|---|---:|---|
| `mov $mRa, SS` | `lda` | `nb=0`, `$mRa ∈ r0..31` | 写 `srSS0` (`E8`) | 7 拍 | 阻塞读 32-bit，`E7` 写回 `mRa`（`srSS0 = 2 \| tlast`） |
| `mov.nb $mRa, SS` | `lda` | `nb=1`, `$mRa ∈ r0..31` | 写 `srSS0` (`E8`) | 7 拍 | 非阻塞读：流空时 `srSS0 = 0`，成功时 `srSS0 = 2 \| tlast` |
| `mov[.nb][.tlast] ms, $src[, r28]` | `st` | `$src ∈ OP_mSclMS` (`r/p/m/dj/dn/dc`) | `.nb` 写 `srMS0` (`E3`) | `E1 读` | 32-bit 字写入 `MS` |
| `mov.ph[.nb][.tlast] ms, $id, $pcktType[, r28]` | `st` | `$id ∈ r0..31` (`[4:0]` 为 5b 流 ID), `$pcktType ∈ imm3` | `.nb` 写 `srMS0` (`E3`) | `E1 读` | 组装数据包头，`[31]` 为奇校验：`{odd_parity[31], 3'b0, src_col[6:0], src_row[4:0], 1'b0, pcktType[2:0], 7'b0, id[4:0]}` |
| `mov.cph[.nb][.tlast] ms, $addr, $nw, $op, $id[, r28]` | `st` | `$addr ∈ m0..7`, `$nw ∈ imm2`, `$op ∈ imm2`, `$id ∈ eR` | `.nb` 写 `srMS0` (`E3`) | `E1 读` | 组装控制包头，`[31]` 为奇校验：`{odd_parity[31], 2'b0, id[4:0], op[1:0], nw[1:0], addr[19:0]}`（`nw` = 字数 - 1） |

> [!NOTE]
> 分组交换模式下，每跳仲裁器匹配包头后把输出端口锁给当前包，直到收到 `TLAST = 1` 才释放。包的最后一拍须用 `mov.tlast ms, ...`（或置 `r28[0] = 1`）。漏发 `TLAST` 会使沿途端口和仲裁器一直被占用，共享它们的后续分组流被阻塞，反压逐跳传播。

---

## 8.4 事件与停机

### 8.4.1 槽内逐 bit 二进制编码（20-bit `ALU` 槽）

```text
Slot: alu (20-bit) | Format: AIE2_event_inst_alu (EVENT $val)
 19    18 17                    6 5         1   0
+--------+-----------------------+-----------+---+
|val[1:0]|     0000_0000_0000    |   10000   | 0 |
+--------+-----------------------+-----------+---+
    2b              12b               5b      1b
```

```text
Slot: alu (20-bit) | Format: AIE2_done_inst_alu (DONE)
 19                             6 5         1   0
+--------------------------------+-----------+---+
|       0000_0000_0000_00        |   01000   | 0 |
+--------------------------------+-----------+---+
               14b                    5b      1b
```

### 8.4.2 语义

1. `event $val`（`$val ∈ {0, 1, 2, 3}`）：向本 Tile 的事件逻辑（Event Trace Unit）发出单周期事件脉冲，对应事件号 `0 → 33 INSTR_EVENT_0`、`1 → 34 INSTR_EVENT_1`、`2 → 68 INSTR_WARNING`、`3 → 69 INSTR_ERROR`。延迟 1 周期，不修改寄存器。
2. `done`：表示本次内核任务完成，使核心停止（Core Disabled / Done 状态位置 1；实测 Trace 在 `done` 后记录到一次 `DISABLED` 转换）。工具链调度模型中 `done` 在 `E4..E6` 生效，按此推算其后最多 5 个包可能已经发射。实测：`done` 之后紧跟的第 1～4 个包中的存储写入可见，第 5 个包起不可见，用 `nop` 填充的对照全部可见；该结果只说明存储写入的可见性，不能据此断言内部提交了几个包，寄存器写回是否同样被取消未确定。软件应在 `done` 之后放至少 5 个无副作用的包（如 `nop`）。
