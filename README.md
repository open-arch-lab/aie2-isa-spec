# AIE2 指令集架构手册与参考模型

> [!IMPORTANT]
> 本仓库基于 AMD 公开文档、开源工具链（`llvm-aie`、`mlir-aie`）与零售硬件实测独立整理，非 AMD 官方文档，不含未公开专有信息，仅供学术研究与学习交流使用，不构成侵权行为。内容按“原样（AS IS）”提供，不附带任何担保。

完整手册见 [tex/aie2_isa.pdf](tex/aie2_isa.pdf)，也可按章阅读下面的 Markdown；配套的 C++20 指令集参考模型与实机对拍探针位于 [model/](model/)。

## 手册章节

1. [aie2_isa.md](aie2_isa.md)：概述、架构特点、位域图与伪代码记法。
2. [01_registers_and_types.md](01_registers_and_types.md)：寄存器、数据类型、舍入与饱和、调用约定。
3. [02_vliw_encoding_and_pipeline.md](02_vliw_encoding_and_pipeline.md)：指令包编码、78 种包模板、流水线时序。
4. [03_scalar_and_control_isa.md](03_scalar_and_control_isa.md)：标量运算、分支、零开销循环。
5. [04_memory_and_agu_isa.md](04_memory_and_agu_isa.md)：寻址、访存、UPS/SRS/打包解包。
6. [05_vector_and_permute_isa.md](05_vector_and_permute_isa.md)：1D 向量运算、`vshuffle`、精度转换。
7. [06_matrix_and_accum_isa.md](06_matrix_and_accum_isa.md)：`conf` 控制字、矩阵乘累加、累加器运算。
8. [07_sync_and_stream_isa.md](07_sync_and_stream_isa.md)：锁、Cascade、AXI-Stream、事件。

另有 [todo.md](todo.md)，跟踪规范中仍需实机确认的问题（不属于规范内容）。

## 目录结构与制作规范

- `pic/`：插图的 SVG 与 PNG。SVG 由 `pic/gen_figures.py` 生成（AGU 图除外），修改后运行 `bash scripts/svg2png.sh` 重新渲染。Markdown 引用 `pic/*.png`，PDF 构建脚本会自动读取同名 `.svg` 生成原生矢量图。
- `tex/`：版式文件 `aie2_isa_manual.sty` 与构建脚本 `build_spec.py`。运行 `bash tex/build.sh` 会从根目录 Markdown 生成 `tex/chapters/*.tex` 并通过 Tectonic 编译 `tex/aie2_isa.pdf`。
- `model/`：C++20 AIE2 架构状态、指令执行语义与机器码解码参考模型（`model/include/aie2/*.hpp`）、单元测试（`model/tests/`）以及 Ryzen 7 8845HS（XDNA1）实机对拍探针（`model/silicon/`）。
- 位域图编写规范：各章 Markdown 中首行以 `Slot:`、`Bundle:`、`Format:` 或 `Register:` 开头的 ```` ```text ```` 字符框用于纯文本审阅，构建 PDF 时由 `tex/build_spec.py` 自动解析并渲染为矢量 TikZ 位域图；手册正文中不写与载体格式相关的说明。

## 构建与测试

重新编译 PDF 手册（需安装 `tectonic`）：

```bash
bash tex/build.sh
```

编译并运行 C++20 参考模型测试：

```bash
cmake -S model -B model/build -DCMAKE_BUILD_TYPE=Release
cmake --build model/build -j
ctest --test-dir model/build --output-on-failure
```

## 修订记录

- 2026-12-16：依据 8845HS 实机探针部分关闭 P-07：
  1. 写回组冲突在目的寄存器不同、部分重叠时的实测后果，以及 `vsrs` 写回拍的印证（§3.4.2 第 1 条）；
  2. `mov` 立即数超出 `simm10` 时汇编器的截断行为（§4.3.1）。
- 2026-12-16：依据 8845HS 实机探针部分关闭 P-06：
  1. 锁等待下在途 load 不提前写回，相对拍距保持（§1.2 第 3 条）；
  2. 等待生效前 load 已完成存储读取（§1.2 第 3 条）；
  3. 流读空停顿下，在途 load 的行为与锁等待相同（§1.2）；
  4. 非阻塞空读后只保证 `srSS0` bit 1 为 0（第 1、7 章）。
- 2026-12-15：依据 8845HS 实机探针关闭 P-02、P-04、P-05、P-08、P-09、P-10、P-11、P-16，部分关闭 P-01、P-03、P-13、P-15：
  1. 地址别名窗口的向量访问与阵列边缘 Tile 的观察（§1.2.1）。
  2. SBZ 位与无关位置 1 的更多实测（§1.4.1）。
  3. `CORE_ID` 全部 16 个 Compute Tile 的读数与字段说明（§2.1.2）。
  4. 寄存器读口冲突的实测后果（§3.4.2 第 3 条）。
  5. 子字存储同拍写冲突的扩充，以及 `vst.conv` 在 `E5` 写 SRAM（§3.4.1、§3.4.2 第 4 条）。
  6. 存储与 `rel` 同包及相隔 1 个包时的可见性（§3.4.2 第 6 条、§8.1.2）。
  7. 分支目标与 `ls`/`le` 不对齐的行为（§4.4.2）。
  8. 循环设置距离与 `lc` 复位残留，`lc = 0` 的触发条件（§4.4.3）。
  9. `conf` 模式全扫与保留位（§7.1.2）。
  10. `vclr` 不更新 `srFPFlags`，浮点异常标志的实测位值与掩码过滤（§7.3）。
  11. `done` 之后寄存器写回保留（§8.4.2）。
- 2026-12-14：待实测清单移至 [todo.md](todo.md)，删除 §1.6；正文去掉探针编号与“待实测”标注，未确认的行为只陈述规范立场。
- 2026-12-13：依据 8845HS 实机探针（数据地址窗口探针、`done` 与锁立即数边界探针）关闭 P-01、P-14，部分关闭 P-04：
  1. 数据地址 `0x00000`～`0x3FFFF` 是 `0x40000`～`0x7FFFF` 的别名（`A ^ 0x40000`），访问置位 `DM_ADDRESS_OUT_OF_RANGE` 事件，核心不停顿（§1.2.1）。
  2. 锁寄存器值取低 7 位按有符号数解释，`rel` 按模 64 回卷并置状态位，`acq -64` 永远等待（§8.1.2）。
  3. `done` 之后第 1～4 个包的存储写入可见，第 5 个包起不可见（§8.4.2）。
- 2026-12-11：依据 8845HS 实机探针 P-06、P-07、P-13、P-15（源码见 `model/silicon/`）修订流水线章节：
  1. 停顿时在途指令整体冻结、拍距保持（§1.2，Bank 冲突停顿）。
  2. `vadd`、`vmac`、`vmac.f` 的旁路可见距离标为实测；标量 X 写回组冲突时，先发射者的结果被丢弃（§3.4.2）。
  3. 补充存储到加载的可见距离表，以及子字存储读改写覆盖同字写入的窗口（§3.4）。
  4. 新增锁指令与访存的间隔：`acq` 之后 1～3 个包内的访存可能先于获取生效，存储到 `rel` 按存储类型相隔 4/6/10 个包（§3.4.2 第 6 条、§8.1.2）；待测事项表新增 P-15。
- 2026-12-10：全文修订：
  1. 更正槽位编码图与字段：`ret lr`、`movx cr`、`lda.tm/st.tm`、VSRS/VCONV/VFLOOR、VACC、`conf` 等。
  2. 与合法编码冲突的 x 位改为真实取值，工具链固定为 0 的位标为 0/SBZ。
  3. 数据存储地址映射改为 `0x40000–0x7FFFF`（S/W/N/E，本地 = E），并补充 `0x80000` 起的 TM 窗口。
  4. `jnzd` 改为按旧值判定。
  5. 流水线冒险改写为 ISA 级发射约束。
  6. 未定义或未经证实的行为标为“未定义（实现相关）”或“待实测”，仍需实机确认的问题见 [todo.md](todo.md)。
  7. 功能单元、吞吐、8845HS 平台与 ABI 内容移入“实现说明（非规范性）”块，并删去营销措辞。
  8. 参考模型同步更新本地存储窗口 `0x70000–0x7FFFF`。

## 开源协议

本仓库全部文档、插图与代码遵循 [Apache License 2.0](LICENSE) 开源协议。
