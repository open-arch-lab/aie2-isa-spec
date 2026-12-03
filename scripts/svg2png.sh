#!/usr/bin/env bash
# 把 SVG 渲染成同名 PNG（2 倍清晰度）。
# 用法：
#   scripts/svg2png.sh                 # 渲染 pic/ 下全部 SVG
#   scripts/svg2png.sh a.svg b.svg     # 只渲染指定文件
# 依赖：google-chrome / chromium（headless）。SVG 根元素需要有 width/height 或 viewBox。
set -euo pipefail

ROOT=$(cd -- "$(dirname -- "$0")/.." && pwd)
CHROME=${CHROME:-$(command -v google-chrome || command -v chromium || command -v chromium-browser || true)}
[ -n "$CHROME" ] || { echo "找不到 chrome/chromium，可用 CHROME=/path 指定" >&2; exit 1; }

if [ "$#" -eq 0 ]; then
  mapfile -d '' -t _svg_files < <(find "$ROOT/pic" -type f -name '*.svg' -print0 2>/dev/null)
  set -- "${_svg_files[@]}"
  [ "$#" -gt 0 ] || { echo "pic/ 下没有 SVG" >&2; exit 0; }
fi

PROFILE=$(mktemp -d)
trap 'rm -rf -- "$PROFILE"' EXIT

for svg in "$@"; do
  svg=$(realpath -- "$svg")
  png="${svg%.svg}.png"
  tag=$(tr '\n' ' ' < "$svg" | grep -o '<svg[^>]*>' | head -n 1)
  w=$(printf '%s' "$tag" | sed -n 's/.*[[:space:]]width="\([0-9.]*\)\(px\)\{0,1\}".*/\1/p')
  h=$(printf '%s' "$tag" | sed -n 's/.*[[:space:]]height="\([0-9.]*\)\(px\)\{0,1\}".*/\1/p')
  if [ -z "$w" ] || [ -z "$h" ]; then
    vb=$(printf '%s' "$tag" | sed -n 's/.*viewBox="\([^"]*\)".*/\1/p')
    w=$(printf '%s' "$vb" | awk '{print $3}')
    h=$(printf '%s' "$vb" | awk '{print $4}')
  fi
  [ -n "$w" ] && [ -n "$h" ] || { echo "无法确定尺寸：$svg" >&2; exit 1; }
  w=$(printf '%.0f' "$w"); h=$(printf '%.0f' "$h")
  "$CHROME" --headless=new --no-sandbox --disable-gpu --hide-scrollbars \
    --user-data-dir="$PROFILE" --force-device-scale-factor=2 \
    --window-size="$w,$h" --screenshot="$png" "file://$svg" >/dev/null 2>&1
  [ -s "$png" ] || { echo "渲染失败：$svg" >&2; exit 1; }
  echo "OK  ${png#"$ROOT"/}  (${w}x${h} @2x)"
done
