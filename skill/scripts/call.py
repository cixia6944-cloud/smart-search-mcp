r"""直连 smart-search MCP 服务器的命令行入口。

常规路径是直接调 `mcp__smart_search__smart_search`（pi 0.99.2 起工具名里的 `-` 会换成
`_`，旧的连字符写法已不存在）；当前会话没加载 MCP 工具时（刚注册完服务器、还没 /reload，
或 exposure 不是 direct），用本脚本走同一个服务器同一个工具，参数与返回完全一致。

在 WSL 里这样跑（查询词之后的第二个参数是可选的 JSON 参数对象）：

  "/mnt/c/Users/14433/AppData/Local/Programs/Python/Python311/python.exe" \
    'C:\Users\14433\.agents\skills\smart-search\scripts\call.py' "查询词" '{"top_k":5,"days":1}'
"""
import asyncio
import json
import os
import sys

# WSL 里跑时 Windows 解释器的 stdout 默认按 cp936 编码，中文出来是乱码，强制 UTF-8。
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

PY = r"C:\Users\14433\AppData\Local\Programs\Python\Python311\python.exe"
SRV = r"C:\Users\14433\AppData\Roaming\CherryStudio\Data\Agents\ogsldhes5\smart_search_server.py"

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
