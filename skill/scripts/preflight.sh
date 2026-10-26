#!/usr/bin/env bash
# smart-search MCP 体检：解释器与依赖、服务器脚本、:19002 重排服务、mcp.json 条目与生效参数、pi 端连接。
# 在 WSL 里跑；涉及 Windows 本机端口的检查一律用 Windows 侧解释器发起。
set -uo pipefail

PY_WIN='C:\Users\14433\AppData\Local\Programs\Python\Python311\python.exe'
PY=/mnt/c/Users/14433/AppData/Local/Programs/Python/Python311/python.exe
SCRIPT_WIN='C:\Users\14433\AppData\Roaming\CherryStudio\Data\Agents\ogsldhes5\smart_search_server.py'
SCRIPT=/mnt/c/Users/14433/AppData/Roaming/CherryStudio/Data/Agents/ogsldhes5/smart_search_server.py
MCP_JSON=/mnt/c/Users/14433/.pi/agent/mcp.json
BGE_TOOL_WIN='C:\Users\14433\自启动工具\本地BGE MinerU gemma2服务\BGE\bge_tool.py'

fail=0
ok()  { printf '  ok    %s\n' "$1"; }
bad() { printf '  FAIL  %s\n' "$1"; fail=1; }

echo '[1/6] 解释器与依赖'
if [ -x "$PY" ]; then
  ok "$PY_WIN"
  if "$PY" -c 'import mcp, requests' 2>/dev/null; then
    ok 'mcp + requests'
  else
    bad "缺依赖，装：\"$PY_WIN\" -m pip install mcp requests"
  fi
else
  bad "找不到 $PY_WIN"
fi

echo '[2/6] 服务器脚本'
if [ -f "$SCRIPT" ]; then ok "$SCRIPT_WIN"; else bad "找不到 $SCRIPT_WIN"; fi

echo '[3/6] BGE 重排 :19002'
health=$("$PY" -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:19002/health',timeout=3).read().decode().strip())" 2>/dev/null)
if [ -n "$health" ]; then
  ok "$health"
else
  bad "未就绪，启动：\"$PY\" '$BGE_TOOL_WIN' start rerank"
fi

echo '[4/6] mcp.json 条目'
if [ -f "$MCP_JSON" ] && grep -q '"smart-search"' "$MCP_JSON"; then
  ok "$MCP_JSON"
else
  bad "缺 smart-search 条目，见 SKILL.md「接通」"
fi

echo '[5/6] 生效参数'
# exposure 必须是 direct，模型才直接看得到 smart_search 工具。
if [ -f "$MCP_JSON" ] && grep -q '"exposure"[[:space:]]*:[[:space:]]*"direct"' "$MCP_JSON"; then
  ok 'exposure = direct'
else
  bad 'exposure 不是 direct（默认 codemode 时模型看不见工具，只能走 codemode 脚本）'
fi
# timeout 不设则用 pi 默认 60 秒，慢查询会被 pi 掐断。
if [ -f "$MCP_JSON" ] && grep -q '"timeout"' "$MCP_JSON"; then
  ok "timeout = $(grep -o '"timeout"[[:space:]]*:[[:space:]]*[0-9]*' "$MCP_JSON" | grep -o '[0-9]*$' | head -n1) s"
else
  bad 'mcp.json 未设 timeout，将用 pi 默认 60 秒，建议改为 180'
fi

echo '[6/6] pi 端连接'
if command -v pi >/dev/null 2>&1; then
  listing=$(pi mcp list 2>&1)
  if printf '%s' "$listing" | grep -q 'smart-search: connected'; then
    ok "$(printf '%s' "$listing" | grep 'smart-search: connected')"
  else
    bad "未连接，pi mcp list 输出：\n$listing"
  fi
else
  printf '  skip  当前环境没有 pi 命令，跳过\n'
fi

exit "$fail"
