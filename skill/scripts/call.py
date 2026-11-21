"""直连 smart-search MCP 服务器的命令行入口。

用途：当前会话没加载 MCP 工具时（刚注册完、还没 reload，或客户端把工具藏起来了），
用本脚本以 stdio 方式起一个服务器进程、调同一个工具，参数与返回完全一致。

用法：
  python scripts/call.py "查询词"
  python scripts/call.py "查询词" '{"top_k":5,"days":1}'

服务器路径默认取仓库根目录下的 smart_search_server.py，可用环境变量
SMART_SEARCH_SERVER 覆盖；解释器用当前运行的 python（sys.executable）。
"""
import asyncio
import json
import os
import pathlib
import sys

# Windows 下 stdout 默认按 cp936 编码，中文会乱码，强制 UTF-8。
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = pathlib.Path(__file__).resolve().parents[2]
PY = sys.executable
SRV = os.environ.get("SMART_SEARCH_SERVER", str(ROOT / "smart_search_server.py"))

USAGE = 'call.py <query> [\'{"max_results":5,"top_k":3,"days":0,"min_score":0.3}\']'


async def main() -> int:
    if len(sys.argv) < 2:
        print("用法: " + USAGE, file=sys.stderr)
        return 2
    params: dict = {"query": sys.argv[1]}
    if len(sys.argv) > 2:
        try:
            params.update(json.loads(sys.argv[2]))
        except json.JSONDecodeError as e:
            print(f"第二个参数不是合法 JSON: {e}\n用法: {USAGE}", file=sys.stderr)
            return 2

    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    server = StdioServerParameters(command=PY, args=[SRV], env=env)
    async with stdio_client(server) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool("smart_search", params)
            for block in result.content:
                text = getattr(block, "text", "")
                if text:
                    print(text)
    return 0 if not result.isError else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
