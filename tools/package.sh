#!/usr/bin/env bash
# 我来教你怎样开口插件打包脚本：产出可被 AstrBot「安装插件 → 从压缩包安装」识别的 zip。
# 用法：bash tools/package.sh [输出目录]（默认 <项目根>/dist）
set -euo pipefail

PLUGIN_NAME="astrbot_plugin_persona_completion"
SRC_DIR="$(cd "$(dirname "$0")/.." && pwd)"
PARENT_DIR="$(dirname "$SRC_DIR")"
OUT_DIR="${1:-$SRC_DIR/dist}"
VERSION="$(grep -m1 '^version:' "$SRC_DIR/metadata.yaml" | awk '{print $2}')"
ZIP_PATH="$OUT_DIR/${PLUGIN_NAME}-v${VERSION}.zip"

mkdir -p "$OUT_DIR"
rm -f "$ZIP_PATH"

# 从父目录打包，zip 内保持单一根目录 <插件名>/（AstrBot 安装时自动展平）
cd "$PARENT_DIR"
zip -rq "$ZIP_PATH" \
  "$PLUGIN_NAME/metadata.yaml" \
  "$PLUGIN_NAME/main.py" \
  "$PLUGIN_NAME/_conf_schema.json" \
  "$PLUGIN_NAME/requirements.txt" \
  "$PLUGIN_NAME/README.md" \
  "$PLUGIN_NAME/core" \
  "$PLUGIN_NAME/pages" \
  "$PLUGIN_NAME/docs" \
  "$PLUGIN_NAME/prompts" \
  "$PLUGIN_NAME/tools" \
  "$PLUGIN_NAME/devdata" \
  -x "*/__pycache__/*" -x "*.pyc" -x "*/.pytest_cache/*" -x "*/dist/*" \
  -x "*/tools/gate.py" -x "*/tools/package.sh"

unzip -l "$ZIP_PATH" | tail -3
echo "已生成：$ZIP_PATH"
echo "大小：$(du -h "$ZIP_PATH" | awk '{print $1}')"
echo "sha256：$(shasum -a 256 "$ZIP_PATH" | awk '{print $1}')"
