#!/usr/bin/env bash
# 一键从仓库根目录 *.md 更新生成 LaTeX 源码并编译 PDF 手册
set -euo pipefail
DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
chmod +x "$DIR/build_spec.py" 2>/dev/null || true
exec python3 "$DIR/build_spec.py" "$@"
