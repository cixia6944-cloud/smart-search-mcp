#!/usr/bin/env bash
# smart-search 环境体检：解释器与依赖、服务器脚本、重排服务（可选）、必要环境变量。
# 用法：bash scripts/preflight.sh
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PY="${PYTHON:-python3}"
SCRIPT="$ROOT/smart_search_server.py"
RERANK_URL="${SMART_SEARCH_RERANK_URL:-http://127.0.0.1:19002/v1/rerank}"
HEALTH_URL="${RERANK_URL%/v1/rerank}/health"

fail=0
ok()  { printf '  ok    %s\n' "$1"; }
bad() { printf '  FAIL  %s\n' "$1"; fail=1; }
skip(){ printf '  skip  %s\n' "$1"; }

echo '[1/4] 解释器与依赖'
if command -v "$PY" >/dev/null 2>&1; then
  ok "$($PY -V 2>&1) ($(command -v "$PY"))"
  if "$PY" -c 'import mcp, requests' 2>/dev/null; then
    ok 'mcp + requests'
  else
    bad "缺依赖，装：$PY -m pip install -r requirements.txt"
  fi
else
  bad "找不到 $PY，用 PYTHON=/path/to/python 指定"
fi

echo '[2/4] 服务器脚本'
if [ -f "$SCRIPT" ]; then ok "$SCRIPT"; else bad "找不到 $SCRIPT"; fi

echo '[3/4] 重排服务（可选）'
if [ "${SMART_SEARCH_RERANK_REQUIRED:-0}" = "1" ]; then
  if "$PY" -c "import urllib.request;urllib.request.urlopen('$HEALTH_URL',timeout=3)" 2>/dev/null; then
    ok "$HEALTH_URL"
  else
    bad "SMART_SEARCH_RERANK_REQUIRED=1 但 $HEALTH_URL 不可达"
  fi
else
  if "$PY" -c "import urllib.request;urllib.request.urlopen('$HEALTH_URL',timeout=2)" 2>/dev/null; then
    ok "$HEALTH_URL"
  else
    skip "重排服务未启动，搜索将保持搜索引擎原始顺序"
  fi
fi

echo '[4/4] 环境变量'
if [ -n "${TAVILY_API_KEY:-}" ]; then ok 'TAVILY_API_KEY 已设置'; else bad 'TAVILY_API_KEY 未设置，搜索会失败'; fi
if [ -n "${SMART_SEARCH_LLM_API_KEY:-}" ]; then ok 'SMART_SEARCH_LLM_API_KEY 已设置'; else skip '未设置 LLM key，整理层会降级为返回 JSON 列表'; fi

exit "$fail"
