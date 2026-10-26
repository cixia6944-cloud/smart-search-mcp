# pi 侧 MCP 参考

只在**配置 / 排障 / 怀疑版本行为变了**时读。日常用搜索不需要这些。

## 事实来源（改动前先查，别猜）

pi 的安装包里自带完整文档与类型定义，行为以它们为准，比记忆和旧笔记可靠：

| 想确认 | 查这里 |
|--------|--------|
| MCP 总体行为、exposure 语义、OAuth、resources | `<pi包>\docs\mcp.md` |
| CLI 参数与退出码 | `<pi包>\docs\cli.md`（`## MCP commands` 段）；或 `pi mcp --help` |
| 配置字段类型与默认值 | `<pi包>\dist\core\mcp-servers.d.ts` |
| 扩展注册工具时的 exposure | `<pi包>\docs\extensions.md`（`### Tool exposure`） |
| 某个版本改了什么 | `<pi包>\CHANGELOG.md`（文件很大，按版本号定位） |

`<pi包>` = `C:\Users\14433\AppData\Roaming\npm\node_modules\@earendil-works\pi-coding-agent`。

要实证工具名这类可执行的事实，直接 import 安装包里的函数跑一遍：

```bash
node --input-type=module -e "
const t = await import('file:///C:/Users/14433/AppData/Roaming/npm/node_modules/@earendil-works/pi-coding-agent/dist/extensions/mcp/tools.js');
console.log(t.createMcpToolName('smart-search','smart_search'));   // mcp__smart_search__smart_search
"
```

## exposure：工具怎么到达模型

| 模式 | 行为 | 适用 |
|------|------|------|
| `codemode`（默认） | 只能在 codemode 脚本里调；既不声明给模型，也不写进 codemode 描述。脚本用 `searchTools()` / `describeTool()` / `ALL_TOOLS` 找 | 通用服务器，尤其是需要脚本组合、过滤调用时 |
| `deferred` | 先由 `tool_search` 加载命中项，之后模型直接调 | 工具很多，但发现后希望直接调 |
| `direct` | 像内置工具一样声明给模型，同时也能被 codemode 调 | 少量常用工具 |
| `hidden` | 已注册但不可达 | 临时下线 |

`codemode-deferred` 是 `codemode` 的旧别名。单工具覆盖用 `toolExposure`（键为服务器原始工具名，`*` 通配；精确名优先于通配，通配之间先匹配者胜）；配 `exposure: hidden` 再放开几个 `direct` 覆盖即可只暴露个别工具。`pi mcp list` 会标出与服务器 exposure 不一致的工具。

## 其它配置项

| 键 | 默认 | 作用 |
|----|------|------|
| `description` | — | 一句话说明服务器提供什么，写进系统提示的 `mcp_servers` 段、用于 `tool_search` 排序、`describeNamespace()` 返回它；不写则连上后取服务端 instructions 首行 |
| `timeout` | 60 | 单次请求超时秒数（服务端的 progress 通知会重置它） |
| `enabled` | true | 置 `false` 保留条目不连接 |
| `cwd` | — | stdio 服务器工作目录；相对路径按会话目录解析 |
| `autoEnableCodemode` | true | 顶层键，`codemode` 服务器连上时是否自动启用 `codemode` 工具 |

`pi mcp add` 只支持 `--exposure`、`--description` 等参数，**`timeout` / `toolExposure` / `enabled` 得手改 `mcp.json`**（或在会话里用 `/mcp` 改 exposure 与启停、登入登出、重连）。

## 生效时机

- 会话开始时后台连接所有启用的服务器。**只有带 `direct` 工具的服务器会被首个提示等待，最多 10 秒**；其余按需等待。
- 外部改过 `mcp.json` 后，在会话里跑 `/reload`，或另开会话。
- 工具结果超过 20 KB 会从中间截断，模型看到 `…N chars truncated…`，完整文本另存临时文件；codemode 脚本拿到的是完整结果。
- 服务器名只允许字母、数字、`_`、`-`；条目非法会被跳过并单独报错，不影响其它服务器。服务器名里 `-` 与 `_` 视为同一个名字。

## 常驻开销（决定要不要动 exposure 时看）

以本机配置实测（字符数；token 按 ~1/汉字、~0.28/ASCII 粗估）：

| 项 | 字符 | 粗估 token | 何时占用 |
|----|------|-----------|----------|
| 技能常驻（name+description+path） | 316 | ~158 | 每请求 |
| MCP 工具定义（`direct` 时） | 733 | ~336 | 每请求 |
| SKILL.md 正文 | 见实时文件 | — | 按需，加载后留会话 |
| 本文件 + operations.md | — | — | 排障时才读 |

改成 `deferred` / `codemode` 可省掉那 ~336 tok/请求（只剩 `mcp_servers` 段一行），代价是模型得先 `tool_search` 或写脚本。目前**故意保持 `direct`**：搜索是随时要用的入口，不值得为省这点 token 换来一次额外往返和漏搜风险。

## 已踩过的坑

**pi 0.99.2 把 MCP 工具名与命名空间里 `[A-Za-z0-9_]` 以外的字符统一替换成 `_`**，`mcp__smart-search__smart_search` 变成了 `mcp__smart_search__smart_search`。同版本还把 `codemode` 从 codemode 描述里撤掉、`codemode-deferred` 变成别名。升级 pi 后若工具「突然找不到」，先查 CHANGELOG 的 MCP 段落。
