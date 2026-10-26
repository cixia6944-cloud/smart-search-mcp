# smart-search-mcp

> Tavily 联网搜索 → 本地 BGE-Reranker 精排 → DeepSeek 去噪整理，以一个 `smart_search` 工具供 MCP 客户端调用的单文件服务器。

## 这个仓库是什么

- **源码 + skill 快照**，快照日期 2026-10-26；原文件仍在原位，本仓库不是运行目录。
- `C:\Users\14433\AppData\Roaming\CherryStudio\Data\Agents\ogsldhes5\smart_search_server.py` → `smart_search_server.py`（Cherry Studio 与本机 pi 共用这一份）。
- `C:\Users\14433\.agents\skills\smart-search\` → `skill/`（`SKILL.md`、`references/`、`scripts/`）。
- 手册 `C:\Users\14433\ai工具\提示词\运维手册-smart-search-MCP.md` → `docs/运维手册-smart-search-MCP.md`；手册中的服务器路径按上面的对应关系换算。
- **快照已把硬编码的 Tavily / DeepSeek 密钥改成空默认值**。运行前必须设置 `TAVILY_API_KEY`；负责整理的 `SMART_SEARCH_LLM_API_KEY` 也应设置，留空则整理层降级为 JSON 输出。详见下文。
- 未纳入：`smart_search_server.py.bak-2026*` 历史备份、`__pycache__/` 缓存、Python 依赖 `mcp`/`requests`（未 vendor）、Cherry Studio 的 `cherrystudio.sqlite` 注册表、BGE 的 llama-server/GGUF 模型与日志、`C:\Users\14433\.pi\agent\mcp.json`。原因：历史副本、缓存、依赖、机器状态、大模型/日志、本机凭证配置。
- `skill/scripts/call.py`、`preflight.sh` 中仍写死原机绝对路径，搬进本仓库后不能原样运行。

## 目录结构

```text
smart-search-mcp/
├── smart_search_server.py       # 唯一入口：Tavily → BGE 重排 → 去重/保底 → DeepSeek 整理
├── skill/
│   ├── SKILL.md                 # pi 侧使用说明：注册、参数、返回格式
│   ├── references/
│   │   ├── mcp-entry.json       # mcp.json 条目模板（direct / timeout 180）
│   │   ├── operations.md        # BGE、常量、排障、备份回滚
│   │   └── pi-mcp.md            # pi 的 exposure / timeout / 工具命名规则
│   └── scripts/
│       ├── call.py              # 直连 MCP 服务器的命令行调用示例
│       └── preflight.sh         # WSL 侧一键体检（沿用了原机路径）
└── docs/运维手册-smart-search-MCP.md
```

## 快速开始（Windows；WSL 见注意事项）

依赖：Python 3.11、`mcp`、`requests`；本机 BGE 重排必须在线于 `127.0.0.1:19002`。

```bat
:: 1) 依赖与 BGE 健康检查（手册验证）
py -3.11 -m pip show mcp requests
curl -s http://127.0.0.1:19002/health

:: 2) 两个 key 必须先设置（值自行填入，绝不提交）
set TAVILY_API_KEY=<your-key>
set SMART_SEARCH_LLM_API_KEY=<your-key>
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8

:: 3) 启动自检：stdin 关闭后退出、无 traceback 即正常
echo. | python smart_search_server.py
```

完整调用（手册给出的临时脚本方式，在仓库根目录执行）：

```bat
py -3.11 -c "import asyncio, smart_search_server as m; print(asyncio.run(m._smart_search({'query':'今天的湖南新闻','days':1,'topic':'news'})))"
```

工具签名：`smart_search(query, max_results=5, top_k=3, days=0, topic="auto", min_score=0.3)`；`query` 必填，越界参数自动 clamp。

接入 MCP：把 `skill/references/mcp-entry.json` 的 `command`/`args` 改成本机 Python 和本仓库脚本的绝对路径，保留 `exposure: direct` 与 `timeout: 180`。`timeout` 不能留 pi 默认的 60 秒，慢查询会被客户端掐断（`skill/references/pi-mcp.md`）。

## 配置与凭证

- `TAVILY_API_KEY`：Tavily 搜索密钥；快照默认为空，**未设置时搜索会失败**。
- `SMART_SEARCH_LLM_API_KEY`：DeepSeek 整理密钥；留空会禁用整理层，返回紧凑 JSON 列表。
- `SMART_SEARCH_LLM_THINKING`：`1`/`true` 打开整理层思考模式，默认 `0`。
- `PYTHONUTF8=1`、`PYTHONIOENCODING=utf-8`：中文 JSON 走 stdio 必需，`mcp-entry.json` 已写入。
- 源码常量仍可调：`LLM_MODEL`、`LLM_TIMEOUT`、`BGE_TIMEOUT`、`min_score` 门槛等；改常量后需重启服务器。
- 新增 `.gitignore` 排除 `__pycache__/`、`*.py[cod]`、`*.bak-*`、`*.log`、`.env`、`.env.*`、`*.key`、`mcp.json`、`.DS_Store`。仓库内没有真实密钥；不要把填好的 `mcp.json` 或 `.env` 提交。

## 状态与已知问题

- 手册验证（2026-08-29）：Tavily → BGE → 去重/保底 → 正文补全 → DeepSeek 整理全链路可用；首次查询实测 11.5 s、缓存命中 0.4 s；LLM 失败会降级为 JSON。
- 本地 BGE（`:19002`）是硬依赖；报 `BGE 重排服务不可用或无有效结果` 时先查健康检查。`:19001` 嵌入已不再被本服务器调用。
- 手册基于 616 行版本；快照为 684 行，新增 `topic` 参数（`auto`/`general`/`news`，共 6 个参数），`LLM_MODEL`/超时/重试/预算也与手册表格不同。**以源码和 `SKILL.md` 为准**，手册中的常量表已滞后。
- 启动日志在未设 `TAVILY_API_KEY` 时仍写“使用内置默认值”，但快照默认值为空，日志措辞会误导；看到 warning 不等于 key 可用。
- WSL2 的 `127.0.0.1:19002` 指向 WSL 自己，必然连接失败；需用 Windows 侧 Python 发起检查，或走默认网关 IP，不能据此判定 BGE 挂了。
- 查询词与结果摘要会发给 Tavily 和 DeepSeek，敏感查询需知悉出站行为；密钥泄露时到两家控制台吊销换新。原机 `smart_search_server.py` 曾内置真实 Tavily key，本快照已清空；该 key 应按已暴露处理并轮换。

## 文档

- `docs/运维手册-smart-search-MCP.md`：架构、参数、常量、排障、版本记录
- `skill/SKILL.md`：pi 侧注册与调用入口
- `skill/references/operations.md`：BGE、环境变量、返回结构与回滚
- `skill/references/pi-mcp.md`：exposure、timeout 与工具命名规则
- `skill/references/mcp-entry.json`：可直接改路径使用的 MCP 条目模板
