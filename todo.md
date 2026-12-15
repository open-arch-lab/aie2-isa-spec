# 待实测事项

这里跟踪规范中仍需实机确认的问题。探针源码与复现方法见 [model/silicon/](model/silicon/)。结论确认后直接修订正文，并从本清单移除。部分已测的项只列剩余未测的部分。

| 编号 | 待确认的问题 | 正文位置 |
|---|---|---|
| P-01 | 数据地址别名窗口（`0x00000`～`0x3FFFF`）在阵列边缘 Tile 上的行为，以及向量、多字访问的行为 | [§1.2.1](aie2_isa.md) |
| P-02 | `lc = 0` 进入零开销循环的行为 | [§4.4.3](03_scalar_and_control_isa.md) |
| P-03 | 循环设置到末包距离不足 112 B 时的后果 | [§4.4.3](03_scalar_and_control_isa.md) |
| P-04 | `done` 之后紧跟的指令包中，寄存器写回是否同样被取消 | [§8.4.2](07_sync_and_stream_isa.md) |
| P-05 | 分支、返回、`ls` 目标不按 16 B 对齐时的行为 | [§4.4.2](03_scalar_and_control_isa.md) |
| P-06 | 锁停顿与流端口停顿期间，在途指令是否冻结、拍距是否保持 | [§1.2](aie2_isa.md) |
| P-07 | 除标量 X 写回组外，其余写回组冲突与结构冒险违反后的实际后果；其他旁路延迟 | [§3.4](02_vliw_encoding_and_pipeline.md) |
| P-08 | SBZ 位写入非零值的行为 | [§1.4.1](aie2_isa.md) |
| P-09 | `conf` 保留位与未列出模式值的行为 | [§7.1](06_matrix_and_accum_isa.md) |
| P-10 | `s0..s3` 的读回宽度与扩展方式；`CORE_ID` 的位域 | [§2.1.2](01_registers_and_types.md) |
| P-11 | `vclr bm` 是否更新 `srFPFlags` | [§7.3.2](06_matrix_and_accum_isa.md) |
| P-13 | `st.s16` 的子字存储窗口，以及窗口内访问其他地址是否安全 | [§3.4](02_vliw_encoding_and_pipeline.md) |
| P-15 | 存储到 `rel` 的最小提交距离；`vst.conv`、`st.s16` 等存储类型，以及锁请求经 MM 或相邻 Tile 的情形 | [§8.1](07_sync_and_stream_isa.md) |
| P-16 | 寄存器读口冲突（如 `st r` 与读 `r` 中 `conf` 的 `vmac` 同包争 `R_RV_PORT`）的实际后果：停顿、读错值，还是汇编器拒绝 | [§3.4](02_vliw_encoding_and_pipeline.md) |
