---
name: smart-search
version: 1.2.0
description: >
  接通并调用本机的 smart-search 搜索引擎 MCP 服务器：Tavily 联网搜索 → 本地 BGE 重排 →
  DeepSeek 去噪整理。含 pi 侧 mcp.json 注册（exposure / description / timeout）、
  :19002 重排服务体检、参数与返回格式。
  用户要联网搜索、查最新资料、核实事实，或遇到「BGE 重排服务不可用」「搜索工具无该结果」，
  或要在这台机器上添加 / 修复 / 调整搜索 MCP 时使用。
---

# 联网搜索（smart-search MCP）

`mcp__smart_search__smart_search` 是本机的联网搜索入口，链路：Tavily 搜索 → 本地 BGE-Reranker-v2-M3 精排 → difflib 去重 + 站点约束 + 质量源保底 → 短摘要补正文 → DeepSeek 整理为「整理 / 推荐关键词 / 来源」。拿到的是整理后文本，不是原始列表。

## 本机常量

| 项 | 值 |
|----|-----|
| MCP 注册名 | `smart-search`（stdio，scope `global`，`exposure: direct`） |
| 工具名 | `mcp__smart_search__smart_search`（下划线，不是连字符） |
| 服务器脚本 | `C:\Users\14433\AppData\Roaming\CherryStudio\Data\Agents\ogsldhes5\smart_search_server.py` |
| 解释器 | `C:\Users\14433\AppData\Local\Programs\Python\Python311\python.exe`（依赖 `mcp`、`requests`，已装） |
| 配置文件 | `C:\Users\14433\.pi\agent\mcp.json`（全局；项目级为 `<项目>\.pi\mcp.json`） |
| 必须在线 | BGE 重排 `POST 127.0.0.1:19002/v1/rerank`；启停 `py C:\Users\14433\自启动工具\本地BGE MinerU gemma2服务\BGE\bge_tool.py start\|stop rerank` |
| 出站接口 | `api.tavily.com`（搜索）、`api.deepseek.com`（整理） |
| 日志 | pi 侧 `C:\Users\14433\.pi\agent\mcp.log`；BGE 侧 `C:\Users\14433\自启动工具\本地BGE MinerU gemma2服务\BGE\bge_rerank.log` |

服务器名里的 `-` 会被 pi 换成 `_`，所以工具名是 `mcp__smart_search__smart_search`；pi 0.99.2 起才如此，旧写法 `mcp__smart-search__smart_search` 已不存在。升级 pi 后工具「突然找不到」时见 [references/pi-mcp.md](references/pi-mcp.md)。

## 接通

`mcp.json` 里应有这条（完整可达文件见 [references/mcp-entry.json](references/mcp-entry.json)）：

```json
{
  "mcpServers": {
    "smart-search": {
      "command": "C:\\Users\\14433\\AppData\\Local\\Programs\\Python\\Python311\\python.exe",
      "args": ["C:\\Users\\14433\\AppData\\Roaming\\CherryStudio\\Data\\Agents\\ogsldhes5\\smart_search_server.py"],
      "env": { "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8" },
      "exposure": "direct",
      "description": "联网搜索：Tavily 检索 + 本地 BGE 精排 + DeepSeek 整理，返回带来源编号的整理结果",
      "timeout": 180
    }
  }
}
```

**`timeout` 要 180，不能留默认的 60。** 这条链路最坏情况远超 60 秒（Tavily 30 s×2 + BGE 120 s×2 + 正文补全 6 s×3 + DeepSeek 60 s×1），60 秒下慢查询会被 pi 掐断，报的是工具超时而不是服务器错误，很容易误判成 BGE 挂了。

写文件用 `pi mcp add`（同名条目直接替换，且不连接）：

```bash
pi mcp add smart-search \
  --exposure direct \
  --description '联网搜索：Tavily 检索 + 本地 BGE 精排 + DeepSeek 整理，返回带来源编号的整理结果' \
  --env PYTHONUTF8=1 --env PYTHONIOENCODING=utf-8 -- \
  'C:\Users\14433\AppData\Local\Programs\Python\Python311\python.exe' \
  'C:\Users\14433\AppData\Roaming\CherryStudio\Data\Agents\ogsldhes5\smart_search_server.py'
```

`timeout` 没有对应参数，随后手改 `mcp.json` 补上；`-l` / `--local` 则写当前项目的 `.pi/mcp.json`。

验证，连上会列出 `smart_search` 工具并返回 0；有启用服务器未连接时退出码为 1，可直接当断言：

```bash
pi mcp list            # smart-search: connected, 1 tool (direct, global)
pi mcp list --json     # servers[].state / exposure / source / tools[]
```

**`exposure` 保持 `direct`**（工具直接进模型工具列表，调起来最省事）。改成 `codemode` / `deferred` 每次请求能省约 336 token，代价是模型得先搜一次才能调——取舍与其余 pi 侧细节见 [references/pi-mcp.md](references/pi-mcp.md)。摘掉服务器用 `pi mcp remove smart-search`。改过 `mcp.json` 后当前会话跑 `/reload` 或另开会话才生效。

## 调用

```
mcp__smart_search__smart_search(query, max_results=5, top_k=3, days=0, min_score=0.3, topic="auto")
```

`query` 必填（关键词或完整问题）；`max_results` 1–20 决定交给 Tavily 的候选数，`top_k` 决定精排后留下的条数（直接影响返回长度），`days` 限定近 N 天（0 不限），但它**只在 news 模式生效**：`topic` 取 `auto`（默认，给了 `days` 就走 news）/ `general` / `news`。Tavily 在 general 模式会静默忽略 `days`，换回来的是一批没有发布时间的聚合首页（实测 `general + days=1` 返回 news.google.com/home、cn.nikkei.com 这类页面），所以查时事、要时效就显式给 `days` 或 `topic="news"`；news 模式的结果带发布时间，服务器会连同当前时间一起交给 LLM 核对，日期不符的条目会被单独列出。另外，news 模式只按主题相关性召回，`今天有哪些重要新闻` 这种零信息查询会换回一堆无关新闻站文章且分数普遍很低，要当日要闻就给具体主题（如 `中美 关税 最新`）。`min_score` 是重排分数门槛（logits 尺度，可为负，>0.3 强相关，结果太少就降到 0.2 重试）。**完整参数说明与默认值以工具 schema 为准，这里不维护第二份。**

越界参数服务器会自动归位，不用手算。同一组 `query/max_results/days` 5 分钟内走缓存（引擎与整理结果共用），重复查亚秒级返回。

会话里还没加载 MCP 工具时（刚注册完服务器、没 `/reload`，或 exposure 不是 `direct`），用 `scripts/call.py` 走同一个服务器和同一个工具，参数写法照上面那行：

```bash
"/mnt/c/Users/14433/AppData/Local/Programs/Python/Python311/python.exe" \
  'C:\Users\14433\.agents\skills\smart-search\scripts\call.py' '查询词' '{"top_k":5,"days":1}'
```

## 返回

正常是三节纯文本：`## 整理`（论断后带来源编号如 `[1]`）、`## 推荐关键词`、`## 来源`（只列 LLM 实际引用过的编号）。

LLM 整理失败（超时、401、余额不足、模型名失效）时降级为紧凑 JSON：`{"query":…,"returned":…,"results":[{rank,score,title,url,content}],"cached":…,"llm":"degraded","llm_error":…}`。结果照样能用，只是没去噪。

错误一律以 JSON 返回，不抛异常：

| 返回 | 含义 | 处置 |
|------|------|------|
| `搜索工具无该结果` | 无结果、正文清洗后为空，或全部低于 `min_score` | 换措辞，或把 `min_score` 降到 0.2；时效查询还要确认走的是 news 模式 |
| `BGE 重排服务不可用或无有效结果` | `:19002` 没起或超时 | 起了再重试，见下面体检 |
| `网络请求失败: …` | Tavily 超时 / 断网 / key 失效 | 重试；持续失败查 key |
| 返回降级 JSON | DeepSeek 侧问题 | 结果可用；恢复整理层见 [references/operations.md](references/operations.md) |
| pi 侧报工具超时（非上述 JSON） | `mcp.json` 的 `timeout` 被改回默认了 | 抬回 180 再重试，见「接通」 |

## 体检

`scripts/preflight.sh` 一次跑完解释器与依赖、服务器脚本、`:19002` 健康、`mcp.json` 条目与 `timeout`、`pi mcp list` 连接：

```bash
bash scripts/preflight.sh
```

脚本探端口用的是 Windows 侧解释器。WSL2 是 NAT 网络，从 WSL 直接 `curl 127.0.0.1:19002` 必然连接被拒，那不是 BGE 挂了。

排障细节（日志、源码常量、key 环境变量、返回结构逐字段、备份回滚）见 [references/operations.md](references/operations.md)。

## 边界

- 服务器会把 query 和抓到的网页正文发给 DeepSeek 做整理，敏感查询自己权衡。
- Tavily 与 DeepSeek 的 key 默认硬编码在服务器脚本常量区，可用 `TAVILY_API_KEY`、`SMART_SEARCH_LLM_API_KEY` 环境变量覆盖（写进 `mcp.json` 的 `env`）。`SMART_SEARCH_LLM_API_KEY` 置空即关掉整理层，直接返回列表。
- 服务器不监听端口，只依赖 `:19002`；`:19001` 嵌入服务归 okf 知识库 MCP 用，与本服务器无关。
- 服务器没声明 MCP resources，pi 的 `list_mcp_resources` / `read_mcp_resource` 对它没有内容可读，不必去查。
