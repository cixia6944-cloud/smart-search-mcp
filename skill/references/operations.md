# smart-search 运维细节

服务器脚本：`C:\Users\14433\AppData\Roaming\CherryStudio\Data\Agents\ogsldhes5\smart_search_server.py`（Cherry Studio 与本机 pi 共用同一份，改完两边都变）。Cherry Studio 侧的注册是 `mcp_server` 表里 `name=smart-search`、`command=python`、args 指向这个脚本，与 pi 的 `mcp.json` 互不影响。

## pi 侧参考

pi 的 MCP 行为（exposure 语义、配置项默认值、生效时机、常驻开销、已踩的命名坑）集中在 [pi-mcp.md](pi-mcp.md)，本文件只管服务器与 BGE 侧。

## 依赖服务

| 服务 | 地址 | 说明 |
|------|------|------|
| BGE-Reranker-v2-M3 | `127.0.0.1:19002` | 必需，挂了搜索直接返回错误 |
| BGE-M3 Embedding | `127.0.0.1:19001` | 本服务器不调用，okf 知识库 MCP 用 |
| Tavily | `api.tavily.com/search` | 搜索后端 |
| DeepSeek | `api.deepseek.com/chat/completions` | 整理层 |

启停与自检（`py` 是 Windows 的 Python 启动器；在 WSL 里换成 Windows 侧 python.exe 的完整路径）：

```bat
py C:\Users\14433\自启动工具\本地BGE MinerU gemma2服务\BGE\bge_tool.py status
py C:\Users\14433\自启动工具\本地BGE MinerU gemma2服务\BGE\bge_tool.py start rerank
py C:\Users\14433\自启动工具\本地BGE MinerU gemma2服务\BGE\bge_tool.py test
py C:\Users\14433\自启动工具\本地BGE MinerU gemma2服务\BGE\bge_tool.py log rerank
```

BGE 监听 `0.0.0.0`，所以 Windows 与 WSL 都能连；健康检查地址固定用 `127.0.0.1:19002/health`（正常返回 `{"status":"ok"}`）。

注意这条路只在 Windows 侧成立。WSL2 是 NAT 网络，WSL 里的 `127.0.0.1` 是 WSL 自己，`curl 127.0.0.1:19002` 必然连接被拒（curl 退出码 7），别据此判定 BGE 挂了。从 WSL 探端口两条路：让 Windows 侧 python.exe 发请求（`preflight.sh` 就是这么做的），或走默认网关 IP（`ip route` 里 default 那个，每次开机变，现查现用，不要写死）。

## 环境变量

| 变量 | 默认 | 作用 |
|------|------|------|
| `TAVILY_API_KEY` | 脚本内置 | Tavily 密钥；用内置值时启动打 WARNING |
| `SMART_SEARCH_LLM_API_KEY` | 脚本内置 | DeepSeek 密钥；置空即关掉整理层 |
| `SMART_SEARCH_LLM_THINKING` | `0` | `1` 打开整理层的思考模式，延迟从 ~2s 升到 ~14s |
| `PYTHONUTF8` / `PYTHONIOENCODING` | — | 中文 JSON 走 stdio 必需，`mcp.json` 的 `env` 已设 |

密钥优先读环境变量，其次用脚本常量区的内置值。要换 key：改 `mcp.json` 的 `env`（或 Cherry Studio 的 `mcp_server.env`），别去改脚本里的明文。

## 源码常量（改完重启生效）

| 常量 | 值 | 含义 |
|------|-----|------|
| `TAVILY_TIMEOUT` / `TAVILY_RETRIES` | 30s / 2 | 搜索超时与退避重试 |
| `TAVILY_MAX_RESULTS` | 20 | `max_results` clamp 上限 |
| `BGE_TIMEOUT` / `BGE_RETRIES` | 120s / 2 | 重排超时与重试 |
| `BGE_WAIT` / `BGE_READY_TTL` | 8s / 30s | 重排就绪等待与就绪状态缓存 |
| `RERANK_TRUNCATE` / `RERANK_BATCH` | 500 字 / 5 条 | 送重排前的截断与分批 |
| `DEDUP_SIM_THRESHOLD` / `MAX_PER_SITE` | 0.95 / 3 | 内容去重阈值；同站最多留几条 |
| `SEARCH_CACHE_TTL` / `SEARCH_CACHE_MAX` | 300s / 128 | 引擎结果与整理结果共用的 LRU+TTL |
| `CONTENT_MIN_LEN` | 300 字 | 低于此长度触发正文补全 |
| `FETCH_TIMEOUT` / `FETCH_MAX_LEN` / `FETCH_MIN_LEN` | 6s / 800 字 / 100 字 | 正文补全的超时、截断、失败线 |
| `ENHANCE_MAX_ITEMS` | 3 | 单次最多补全几条 |
| `QUALITY_BOOST_TOP` / `QUALITY_SITES` | 2 / 8 域名 | 质量源保底条数与名单（cnki.net、cssn.cn、gov.cn、edu.cn、people.com.cn、xinhuanet.com、qstheory.cn、gmw.cn） |
| `LLM_MODEL` | `deepseek-v4-flash` | 整理层模型，名字失效按 API 报错提示改 |
| `LLM_TIMEOUT` / `LLM_RETRIES` | 60s / 1 | 整理超时与重试 |
| `LLM_MAX_RESULTS` / `LLM_MAX_TOKENS` | 10 条 / 4096 | 送整理的结果数上限与生成预算 |
| `LLM_TOKENS_RETRY` | 3 | `finish_reason=length` 且 content 为空时放大预算重试的倍数 |
| `LLM_CONTENT_CHARS` | 800 | 每条结果送整理的正文长度 |

## 返回结构

正常：`## 整理` / `## 推荐关键词` / `## 来源` 三节文本；`## 来源` 由代码拼装，只列 LLM 引用过的编号，LLM 一个编号都没引用时列全部。

降级（未配置 key 或 LLM 调用失败）：

```json
{
  "query": "…",
  "returned": 3,
  "results": [{ "rank": 1, "score": 8.8, "title": "…", "url": "…", "content": "…", "source_boost": true }],
  "cached": false,
  "llm": "degraded",
  "llm_error": "Timeout: …"
}
```

`source_boost: true` 是质量源保底补进来的条目，排在主结果后面。

错误 JSON 一览：`搜索工具无该结果`（可带 `min_score`）、`BGE 重排服务不可用或无有效结果`、`网络请求失败: …`、`响应解析失败: …`、`参数错误: …`、`未知错误: …`。`handle_call_tool` 全捕获，不泄 traceback。

## 日志与排障

- 服务器自身的 `logging` 写 stderr，由拉起方接管。pi 侧在连接失败时于 `pi mcp list` / `/mcp` 显示 stderr 尾部；Cherry Studio 收在 `...\Data\logs\`。关键行：`LLM 整理失败, 降级为列表输出`、`等待 BGE(rerank) 就绪`、`BGE(rerank) 连接超时`。
- BGE 进程日志：`C:\Users\14433\自启动工具\本地BGE MinerU gemma2服务\BGE\bge_rerank.log`。

| 症状 | 根因 | 处置 |
|------|------|------|
| `BGE 重排服务不可用或无有效结果` | `:19002` 未监听或模型未加载 | `bge_tool.py start rerank` |
| `搜索工具无该结果` | 真无结果，或全低于门槛 | 调低 `min_score` 到 0.2，或换措辞 |
| 返回降级 JSON | DeepSeek 超时 / 401 / 余额 / 模型名失效 | 看 stderr 的 `LLM 整理失败`；查 DeepSeek 控制台与 `LLM_MODEL` |
| `网络请求失败` | Tavily 超时、断网、key 失效 | 查外网与 `TAVILY_API_KEY` |
| `cached:true` 但内容偏旧 | 300s TTL 内重复同一组参数 | 正常；等 TTL 过期或改参数 |
| 启动报 ImportError | 依赖缺失 | 见 preflight 第 1 项 |
| `pi mcp list` 显示未连接 | 解释器路径错、脚本被挪走 | 对着 stderr 尾部改 `mcp.json` |

## 备份与回滚

改服务器脚本前先备份：`copy smart_search_server.py smart_search_server.py.bak-<日期>`，同目录已有一批 `.bak-20260829*` 历史版本。回滚就是覆盖回主文件名，注册信息不用动。脚本的历史设计文档与运维手册另存于 `C:\Users\14433\Desktop\新建文件夹\pi-agent-plugins\skills\user\projects\smart-search_20260916\`。

## 安全

- 两把 key 明文写在脚本常量区（环境变量可覆盖）；怀疑泄漏就去各自控制台吊销换新。
- 外联范围：`api.tavily.com`、`api.deepseek.com`、搜索结果目标网页（正文补全，限 http/https）、本地 `:19002`。
- 参数已 clamp，异常统一转 JSON。
