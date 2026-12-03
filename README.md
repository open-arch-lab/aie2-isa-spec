# AIE2 指令集架构手册与参考模型

> [!IMPORTANT]
> **免责声明（Disclaimer）**
>
> 1. **学习交流用途**：本仓库**仅供学术研究、个人学习与技术交流使用**，不用于任何商业目的，亦不代表 AMD（Advanced Micro Devices, Inc.）官方立场，与 AMD 无任何隶属、授权或背书关系。文中提及的 AMD、Xilinx、AI Engine、XDNA、Ryzen、Versal 等名称均为其各自所有者的商标或标识。
> 2. **公开来源与非侵权说明**：本仓库中的文档、配图与 C++20 参考模型全部依据 AMD 公开发布的技术手册（AM020、UG1583、AM025、XAPP1406）、开源编译器仓库（[Xilinx/llvm-aie](https://github.com/Xilinx/llvm-aie)、[Xilinx/mlir-aie](https://github.com/Xilinx/mlir-aie)）以及零售硬件实测结果独立编写整理，不包含任何受保密协议（NDA）约束或未公开的专有信息，不构成任何侵权行为。如有任何疑问或权利异议，请提交 Issue 联系处理。
> 3. **免责条款**：本项目所有内容按“原样（AS IS）”提供，不附带任何形式的准确性或适用性担保，使用者需自行承担使用风险。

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
