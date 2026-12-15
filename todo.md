# 待实测事项

这里跟踪规范中仍需实机确认的问题。探针源码与复现方法见 [model/silicon/](model/silicon/)。结论确认后直接修订正文，并从本清单移除。部分已测的项只列剩余未测的部分。

| 编号 | 待确认的问题 | 正文位置 |
|---|---|---|
| P-01 | 数据地址别名窗口（`0x00000`～`0x3FFFF`）在阵列边缘 Tile 上的行为，以及向量、多字访问的行为 | [§1.2.1](aie2_isa.md) |
| P-02 | `lc = 0` 进入零开销循环：早期观察到的“一次直接落下”的确切触发条件；`le` 不按 16 B 对齐时的行为 | [§4.4.3](03_scalar_and_control_isa.md) |
| P-03 | 循环设置到末包的安全距离下限（位于 64～80 B 之间，确切值未定）；`lc = 3` 以外的其他计数值 | [§4.4.3](03_scalar_and_control_isa.md) |
| P-04 | `done` 之后紧跟的指令包中，寄存器写回是否同样被取消 | [§8.4.2](07_sync_and_stream_isa.md) |
| P-05 | 2 mod 16 以外的其他目标偏移；间接分支目标；`le` 不对齐 | [§4.4.2](03_scalar_and_control_isa.md) |
| P-06 | 流端口停顿期间在途指令是否冻结；锁停顿下区分整体冻结与部分排空 | [§1.2](aie2_isa.md) |
| P-07 | 写回组冲突的剩余范围：目的寄存器不同时 `lda`/`mova`、`vlda`/`vpack` 两组的 load 写回是否同样被丢弃；`vsrs`（`E4`）等其他组合；结构冒险违反后的实际后果；其他旁路延迟 | [§3.4](02_vliw_encoding_and_pipeline.md) |
| P-08 | 其他指令格式与 SBZ 位写入非零值的一般行为 | [§1.4.1](aie2_isa.md) |
| P-09 | 其余 `conf` 保留位与未列出模式值的组合 | [§7.1](06_matrix_and_accum_isa.md) |
| P-10 | `CORE_ID` 字段的确切宽度，以及更大网格上的取值 | [§2.1.2](01_registers_and_types.md) |
| P-11 | `vclr bm` 在其他 `crFPMask` 取值与浮点异常条件下是否更新 `srFPFlags` | [§7.3.2](06_matrix_and_accum_isa.md) |
| P-13 | 子字存储之后相隔 6 个包的存储：`st.s8` 是否同样丢失子字写回；相隔 6 个包的是向量存储（`vst` 等）或其他存储类型时是否相同 | [§3.4](02_vliw_encoding_and_pipeline.md) |
| P-15 | 存储到 `rel` 的剩余情形：存储与 `rel` 在同一个包内（相隔 0）；锁请求经 MM 的短距离情形；`st.s8`、`vst.pack` 等其他存储类型 | [§8.1](07_sync_and_stream_isa.md) |
| P-16 | 寄存器读口冲突（如 `st r` 与读 `r` 中 `conf` 的 `vmac` 同包争 `R_RV_PORT`）的实际后果：停顿、读错值，还是汇编器拒绝 | [§3.4](02_vliw_encoding_and_pipeline.md) |
