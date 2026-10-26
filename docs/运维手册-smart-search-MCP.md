# smart-search 搜索引擎 MCP 服务器 · 运维手册

> 版本：2026-08-29（基于源码 `smart_search_server.py` 逐行核对 + 本机实测；2026-08-29 删博查、接 LLM 整理层、大精简重构）
> 适用：Cherry Studio 智能体框架下的「搜索引擎」MCP 服务器

---

## 0. 速览

| 项目 | 值 |
|---|---|
| 服务器脚本 | `C:\Users\14433\AppData\Roaming\CherryStudio\Data\Agents\ogsldhes5\smart_search_server.py`（616 行） |
| MCP 注册名 | `smart-search`（stdio 类型） |
| 对外工具 | `smart_search`（唯一，统一搜索入口） |
| 联网搜索 | Tavily API（`https://api.tavily.com/search`），单引擎（博查已于 2026-08-29 删除） |
| 本地模型 | 仅 BGE-Reranker-v2-M3 重排（`:19002`）——**不再依赖 `:19001` 嵌入**（:19001 原由 okf 知识库 MCP 使用，okf 已于 2026-10-18 删除，与本服务器无关了） |
| LLM 整理 | DeepSeek `deepseek-v4-flash-vision-exp`（`https://api.deepseek.com/chat/completions`），key 走 `SMART_SEARCH_LLM_API_KEY` 环境变量或内置默认 |
| 运行解释器 | Python 3.11（PATH 优先级第一） |
| 依赖包 | `mcp`、`requests`（无新增依赖） |
| 工作目录 | 即脚本所在目录（由 Cherry Studio 拉起时继承） |

**一句话**：Tavily 搜索 → URL 去重合并 → 本地 BGE 全量重排（候选 ≤20）→ difflib 内容去重 + 站点约束 → `min_score` 过滤 → 质量源保底 → 短摘要补全正文 → **DeepSeek 去噪整理为「## 整理 / ## 推荐关键词 / ## 来源」固定格式**（LLM 失败降级为紧凑 JSON 列表）。

---

## 1. 架构与数据流

```
Cherry Studio 智能体 → MCP 客户端（stdio 管道）→ smart_search_server.py (Python 3.11)

① Tavily 搜索 ──────▶ api.tavily.com（30s 超时，重试 2 次）
      │  引擎结果缓存（LRU 128 条，TTL 300s，键=query/max_results/days）
② _build_documents 清洗（clean_content 去表格/面包屑/空行）
③ BGE 全量重排 ──────▶ 127.0.0.1:19002（120s 超时，500 字截断，5 条/批）
      │  就绪 TTL 缓存（30s，挂了自动重探最多 8s）
④ difflib 内容去重(>0.95) + 站点约束(同站 ≤3)   ← 纯文本，无外部依赖
⑤ min_score(默认 0.3) 过滤 → top_k(默认 3)
⑥ 质量源保底（edu.cn 等 8 域名，≤2 条，source_boost 标注）
⑦ 短摘要(<300字)并行抓全文（6s 超时，失败保留原摘要）
⑧ DeepSeek LLM 整理 ─▶ api.deepseek.com（30s 超时，不重试）
      │  整理结果缓存（同键同 TTL，重复 query 亚秒级返回）
      ▼
返回纯文本「## 整理 / ## 推荐关键词 / ## 来源」
（LLM 失败 → 降级为紧凑 JSON {query, returned, results, cached}）
```

- 服务器本身**不监听任何端口**（stdio 通信），唯一本地依赖是 `:19002` 重排。
- **`include_chunks` 段落召回已于 2026-08-29 删除**（原 rag_search 遗留），工具 schema 只剩 5 个参数。

---

## 2. 文件与路径清单

| 路径 | 作用 |
|---|---|
| `...\Agents\ogsldhes5\smart_search_server.py` | 服务器主程序（唯一入口，2026-08-29 精简重构版） |
| `...\Agents\ogsldhes5\smart_search_server.py.bak-20260829c` | 精简重构前备份（含 include_chunks + 嵌入去重，回滚用） |
| `...\Agents\ogsldhes5\smart_search_server.py.bak-20260829b` | LLM 整理层接入前备份 |
| `...\Agents\ogsldhes5\smart_search_server.py.bak-20260829` | 删博查前备份（双引擎版） |
| `...\Agents\ogsldhes5\smart_search_server.py.bak-20260813/16/18` | 更早历史备份（确认新版稳定后可清理） |
| `...\Data\cherrystudio.sqlite`（表 `mcp_server`，id=308244fd-...） | MCP 注册表（注册方式未变，无需动） |
| `C:\Users\14433\自启动工具\本地BGE MinerU gemma2服务\BGE\llama-server\` | llama-server.exe + BGE GGUF 模型（本服务器只用 reranker 那个） |
| `C:\Users\14433\自启动工具\本地BGE MinerU gemma2服务\BGE\BGE启动.bat` | BGE 服务启停/状态/显存（原独立管理工具 2026-10-18 已被取代，逻辑并入 `bge_tool.py`） |
| `C:\Users\14433\自启动工具\启动社科知识库MCP.bat` | 预热 BGE 的便捷入口（okf MCP 用） |

> ⚠️ 2026-10-18 已废弃：okf 知识库连同其 MCP 已删除，本节仅存档。

> 注：`docs\superpowers\specs\` 下的三份 2026-08-16 设计规格描述的双引擎/嵌入去重/chunks 方案已部分过时，仅作历史参考。

---

## 3. 依赖服务

### 3.1 本地 BGE 重排（必须在线）

| 端口 | 服务 | 模型文件 |
|---|---|---|
| `127.0.0.1:19002` | BGE-Reranker-v2-M3 | `llama-server\bge-reranker-v2-m3-Q4_K_M.gguf` |

健康检查：`curl -s http://127.0.0.1:19002/health` → `{"status":"ok"}`
（`:19001` 嵌入服务本服务器已不再调用；okf 知识库 MCP 曾依赖它，okf 已于 2026-10-18 删除，两套服务互不影响。）

### 3.2 DeepSeek API（LLM 整理层）

- 端点 `https://api.deepseek.com/chat/completions`，模型 `deepseek-v4-flash-vision-exp`（2026-08-29 实测有效；DeepSeek 当前有效模型名以 API 报错提示为准）。
- key：环境变量 `SMART_SEARCH_LLM_API_KEY` 优先，否则用源码内置默认值。
- **key 为空 = 整理层禁用，自动降级为 JSON 列表输出**（相当于总开关）。

---

## 4. 启停 / 重启

### 4.1 注册信息（未变）

```
mcp_server 表: name=smart-search, type=stdio, command=python,
args=["...\ogsldhes5\smart_search_server.py"], long_running=1, timeout=240, is_active=1
```

### 4.2 重启流程（改代码后生效）

Cherry Studio 设置 → MCP 服务器 → smart-search → 停用再启用（或重启主程序）。

### 4.3 手动测试

```bat
echo. | python "C:\Users\14433\AppData\Roaming\CherryStudio\Data\Agents\ogsldhes5\smart_search_server.py"
```

打印 WARNING（key 用内置默认）后因 stdin 关闭退出、无 traceback 即正常。
完整调用验证可写临时脚本：`import smart_search_server as m; asyncio.run(m._smart_search({"query": "..."}))`。

---

## 5. 配置项

### 5.1 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `TAVILY_API_KEY` | 环境变量 `TAVILY_API_KEY` | Tavily 密钥；本快照已移除内置默认值，未设置时搜索会失败 |
| `SMART_SEARCH_LLM_API_KEY` | 内置 DeepSeek key | LLM 整理密钥；**置空 = 整理层禁用，走降级输出** |

> 环境变量优先于内置默认。注入方式：改 `mcp_server` 表 `env` 字段（如 `{"SMART_SEARCH_LLM_API_KEY": "sk-..."}`）。

### 5.2 源码常量（修改需重启生效）

| 常量 | 值 | 含义 |
|---|---|---|
| `TAVILY_TIMEOUT` | 30 s | Tavily 请求超时 |
| `BGE_TIMEOUT` | 120 s | 重排请求超时 |
| `BGE_WAIT` / `BGE_READY_TTL` | 8 s / 30 s | 重排服务等待与就绪缓存 |
| `TAVILY_RETRIES` / `BGE_RETRIES` | 2 次 | 指数退避重试（0.5s/1s） |
| `RERANK_TRUNCATE` / `RERANK_BATCH` | 500 字 / 5 条 | 重排截断与分批 |
| `TAVILY_MAX_RESULTS` | 20 | Tavily 单次上限（也是 max_results clamp 上限） |
| `DEDUP_SIM_THRESHOLD` | 0.95 | difflib 内容去重阈值（只删真转载） |
| `MAX_PER_SITE` | 3 | 同站点最多保留条数 |
| `SEARCH_CACHE_TTL` / `SEARCH_CACHE_MAX` | 300 s / 128 | 引擎结果与 LLM 整理共用缓存参数 |
| `CONTENT_MIN_LEN` / `FETCH_TIMEOUT` / `FETCH_MAX_LEN` / `FETCH_MIN_LEN` | 300 字 / 6 s / 800 字 / 100 字 | 正文补全触发/超时/截断/失败线 |
| `QUALITY_BOOST_TOP` / `QUALITY_SITES` | 2 / 8 域名 | 质量源保底（cnki.net/cssn.cn/gov.cn/edu.cn/people.com.cn/xinhuanet.com/qstheory.cn/gmw.cn，可按领域增改） |
| `LLM_API_URL` / `LLM_MODEL` | deepseek 端点 / `deepseek-v4-flash-vision-exp` | LLM 整理后端 |
| `LLM_TIMEOUT` / `LLM_RETRIES` | 30 s / 0 | 整理超时；失败直接降级不重试（控延迟） |
| `LLM_MAX_RESULTS` / `LLM_MAX_TOKENS` | 10 条 / 1024 | 送入 LLM 的结果数 / 生成上限 |
| `LLM_SYSTEM_PROMPT` | 常量 | "文档整理者"系统提示词（纯常量，无变量；变量 query+结果全在用户消息） |

### 5.3 工具参数（`smart_search`）

| 参数 | 默认 | 范围 | 说明 |
|---|---|---|---|
| `query` | 必填 | — | 搜索关键词/问题 |
| `max_results` | 5 | 1–20 | 候选条数（2026-08-29 上限由 50 收紧为 Tavily 实际上限 20） |
| `top_k` | 3 | 1–max_results | 精排后保留条数 |
| `days` | 0 | 0–365 | 限近 N 天（0=不限） |
| `min_score` | 0.3 | float | 相关性门槛（rerank logits 尺度，>0.3 强相关） |

非法/越界参数自动 clamp 归位。~~`include_chunks` / `chunk_top_k` 已删除~~（传入会被忽略）。

---

## 6. 返回结构

### 6.1 正常（LLM 整理成功）——纯文本固定三节

```
## 整理
<去噪精简后的整理内容，论断后标注来源编号如 [1]>
## 推荐关键词
<3~5 个进一步探究的关键词，顿号分隔>
## 来源
[1] 标题 — URL          ← 代码拼装，只列 LLM 实际引用过的编号
[3] 标题 — URL             （LLM 未引用任何编号时列出全部）
```

### 6.2 降级（LLM 失败/key 为空）——紧凑 JSON

```json
{"query":"...","returned":3,"results":[{"rank":1,"score":8.8,"title":"...","url":"...","content":"..."}],"cached":false}
```

### 6.3 错误（均以 JSON 返回，不抛异常）

- `{"error":"搜索工具无该结果"}` —— 无结果 / 清洗后无正文 / 全部低于 min_score
- `{"error":"搜索工具无该结果","min_score":0.3}` —— 同上，附门槛值可调低重试
- `{"error":"BGE 重排服务不可用或无有效结果"}` —— `:19002` 未在线/超时
- `{"error":"网络请求失败: ..."}` —— Tavily 超时/断网/key 失效

---

## 7. 日志与排障

### 7.1 日志在哪

- 服务器自身：`logging` 输出 stderr，由 Cherry Studio 捕获（`...\Data\logs\`）。关键日志：`LLM 整理失败, 降级为列表输出`、`等待 BGE(rerank) 就绪`。
- BGE 进程日志：`C:\Users\14433\自启动工具\本地BGE MinerU gemma2服务\BGE\bge_rerank.log`。

### 7.2 常见故障对照表

| 症状 | 根因 | 处置 |
|---|---|---|
| 返回 "BGE 重排服务不可用或无有效结果" | `:19002` 未监听 / 模型未加载 | `curl 127.0.0.1:19002/health`；跑 `C:\Users\14433\自启动工具\本地BGE MinerU gemma2服务\BGE\BGE启动.bat`（选项 1 = 启动全部）|
| 返回 "搜索工具无该结果" | 无结果 或 全部低于 min_score | 调低 `min_score`（如 0.2）重试；换措辞 |
| 返回 JSON 而非整理文本 | LLM 失败（超时/401/余额）或 key 为空 | 看 stderr 日志 `LLM 整理失败`；查 DeepSeek 控制台；确认 key |
| 整理报模型不存在（HTTP 400） | `LLM_MODEL` 名失效 | 按 DeepSeek 报错提示的可用模型名改常量 |
| "网络请求失败" | Tavily 超时（30s）/断网/key 失效 | 检查外网与 key；重试 |
| `cached:true` 但结果偏旧 | 300s TTL 内重复 query（引擎+整理双层缓存） | 正常；等 TTL 过期或改参数 |
| 启动报 ImportError | 依赖缺失 | `py -3.11 -m pip show mcp requests` |
| 报端口相关错误 | 与本服务器无关（不监听端口） | `netstat -ano \| findstr "19002"`（:19001 原归 okf 管，okf 已于 2026-10-18 删除） |

**一键体检**：
```bat
curl -s http://127.0.0.1:19002/health
py -3.11 -c "import mcp, requests; print(mcp.__version__, requests.__version__)"
:: DeepSeek key 有效性（正常回 completion 即有效；401 为 key 失效）
```

---

## 8. 备份与恢复

- 现网改版前**必做**：`copy smart_search_server.py smart_search_server.py.bak-<日期>`。
- 恢复：备份覆盖回主文件名即可，注册表不动。
- 回滚到精简重构前：`copy smart_search_server.py.bak-20260829c smart_search_server.py`（该版含 include_chunks 与嵌入去重，依赖 :19001）。

---

## 9. 安全注意事项

1. **Tavily 与 DeepSeek 两把 key 均明文硬编码**在源码常量区（环境变量可覆盖）。怀疑泄漏：到各自控制台吊销换新，改源码默认值或经 `mcp_server.env` 注入。
2. 服务器外联面：`api.tavily.com`、`api.deepseek.com`、搜索结果目标网页（正文补全，http/https 白名单）、本地 `:19002`。无其他回调。
3. 参数已 clamp 防注入，`handle_call_tool` 全捕获异常转 JSON，不泄露 traceback。
4. LLM 整理会把搜索结果（标题+内容摘要+URL）发送给 DeepSeek——**敏感查询需知悉此出站行为**。

---

## 10. 版本变更记录

| 日期 | 变更 |
|---|---|
| 2026-08-29（晚） | **LLM 整理层 + 大精简重构**：① 新增第④级 LLM 整理（DeepSeek deepseek-v4-flash-vision-exp，系统提示词常量，输出「整理/推荐关键词/来源」固定格式，整理结果随引擎缓存同 TTL 缓存）；② 删除 `include_chunks`/`chunk_top_k` 段落召回链路；③ 内容去重由 BGE 嵌入改为 difflib 纯文本，**`:19001` 不再被本服务器依赖**；④ 删 URL 规范化去重（单引擎冗余）、观测字段（total_searched/dedup_removed/sites/content_enhanced）、`indent=2`、死参数与冗余分支；⑤ `## 来源` 只列 LLM 实际引用的编号。616 行（重构前 765）。备份 `.bak-20260829c`。实测：首次 11.5s，缓存命中 0.4s |
| 2026-08-29（早） | **删博查**：移除 `BOCHA_API_KEY`/`bocha_search`/双引擎分发，`max_results` 上限 50→20。备份 `.bak-20260829` |
| 2026-08-18 | token 优化：`max_results` 10→5、`top_k` 5→3、`FETCH_MAX_LEN` 2000→800。备份 `.bak-20260818` |
| 2026-08-16 | 双引擎增强版（博查并行、候选扩宽、缓存、质量源保底、正文补全）。备份 `.bak-20260816` |
| 2026-08-13 | 精简版：移除 compress 系列工具。备份 `.bak-20260813` |

> 原三工具关系：`smart_search` / `deep_search` / `rag_search` 均已合并——联网搜索+重排为主链，段落召回能力已随 2026-08-29 精简移除（原由 okf 知识库 MCP 的 `search_propositions`/`find_related` 承担 RAG 段落召回；okf 已于 2026-10-18 删除，该能力不再可用）。

---

*手册核对时间：2026-08-29。运行时数据（端口、健康、模型名、耗时）均来自当日实测，若环境变动请以实测为准。*
