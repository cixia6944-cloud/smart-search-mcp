"""
smart_search MCP Server
Tavily + Exa + 知乎 + Brave 多源联网搜索 → BGE cross-encoder rerank → LLM 去噪整理 → 固定格式输出

职责: 联网搜索 + 相关性过滤 + LLM 去噪整理。原 compress / rag_search 系列能力已移除。

工程能力(概要): 多引擎并发检索(未配置凭据的源自动剔除, 单源失败降级为空不拖垮整体)
+ 全异步化 + 连接池; 指数退避重试; BGE 就绪 TTL;
参数 clamp; rerank 截断分批; 引擎/整理结果缓存(LRU+TTL); 内容级去重
(difflib) + 站点约束 + 质量源保底; 短摘要正文补全; LLM 整理(DeepSeek, 默认关闭 thinking 以控延迟与预算)。

外部依赖全部走环境变量，见 .env.example：
- 搜索引擎：Tavily 必填；Exa、知乎、Brave 可选，未配置的源自动剔除
- 重排服务（默认本机 :19002）可选：未部署时降级为引擎原始顺序，
  置 SMART_SEARCH_RERANK_REQUIRED=1 改为强制要求
- LLM 整理层可选：不配 key 则跳过整理，直接返回 JSON 列表
"""
import asyncio
import copy
import ctypes
import difflib
from datetime import datetime, timedelta

try:  # 仅 Windows 的凭据管理器要用；Linux/macOS 上这个导入会失败，不能让它拖垮整个模块
    from ctypes import wintypes
except (ImportError, ValueError):  # pragma: no cover - 平台差异
    wintypes = None  # type: ignore[assignment]
import json
import logging
import os
import re
import threading
import time
from collections import OrderedDict
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlparse

import requests
import mcp.server.stdio
import mcp.types as types
from mcp.server import Server

BASE_DIR = Path(__file__).resolve().parent

# ── 配置 ──────────────────────────────────────────────────────────
TAVILY_API_KEY = os.environ.get("TAVILY_API_KEY", "").strip()
TAVILY_SEARCH_URL = os.environ.get("SMART_SEARCH_TAVILY_URL", "https://api.tavily.com/search")

# 重排服务（可选）。默认指向本机 llama.cpp + bge-reranker-v2-m3 的 /v1/rerank。
# 不部署时留 SMART_SEARCH_RERANK_REQUIRED=0（默认），搜索降级为引擎原始顺序。
RERANK_URL = os.environ.get("SMART_SEARCH_RERANK_URL", "http://127.0.0.1:19002/v1/rerank")
RERANK_MODEL = os.environ.get("SMART_SEARCH_RERANK_MODEL", "bge-reranker-v2-m3")
RERANK_REQUIRED = os.environ.get("SMART_SEARCH_RERANK_REQUIRED", "0").strip().lower() in ("1", "true", "yes", "on")

# ── 多引擎配置（2026-11-19 新增: Exa + 知乎；2026-11-28 新增: Brave） ──
EXA_API_KEY = os.environ.get("EXA_API_KEY", "").strip()
EXA_CRED_TARGET = "exa:api-key"   # Windows 凭据管理器条目（hub 起子进程时不注入此环境变量）
EXA_SEARCH_URL = "https://api.exa.ai/search"
EXA_TIMEOUT = 30
ZHIHU_ACCESS_SECRET = os.environ.get("ZHIHU_ACCESS_SECRET", "").strip()  # 跨平台首选；非 Windows 只能走它
ZHIHU_CRED_TARGET = "zhihu-cli:access-secret"   # Windows 凭据管理器条目名
ZHIHU_SEARCH_URL = "https://developer.zhihu.com/api/v1/content/zhihu_search"
ZHIHU_TIMEOUT = 30
BRAVE_CRED_TARGET = "brave:api-key"
BRAVE_SEARCH_URL = "https://api.search.brave.com/res/v1/web/search"
BRAVE_TIMEOUT = 25
BRAVE_PROXY = os.environ.get("BRAVE_PROXY", "").strip()
QUOTA_RULES = {
    "tavily": {"limit": 1000, "unit": "credits", "period": "month"},
    "exa":    {"limit": 10.0, "unit": "usd",     "period": "month"},
    "zhihu":  {"limit": 5000, "unit": "count",   "period": "day"},
    "brave":  {"limit": 1000, "unit": "count",   "period": "month"},
}
QUOTA_FILE = BASE_DIR / "state" / "search_quota.json"
_quota_lock = threading.Lock()
MAX_POOL_FACTOR = 2            # 候选池 = max_results * 该倍数（多源合并后先粗筛，交给 rerank 精排）

TAVILY_TIMEOUT = 30            # Tavily 请求超时（秒）
BGE_TIMEOUT = 120              # BGE 请求超时（秒）
BGE_WAIT = 8                   # BGE 等待就绪最大秒数
BGE_READY_TTL = 30.0           # 就绪状态有效期（秒），超时后重新探测（服务可能被回收）
TAVILY_RETRIES = 2             # Tavily 额外重试次数（指数退避）
BGE_RETRIES = 2                # BGE 额外重试次数
RERANK_TRUNCATE = 500          # rerank 前单文档截断字符数（规避长文本 500/OOM）
RERANK_BATCH = 5               # rerank 每批文档数

# ── 效果优化 / 增强配置（2026-08-16 新增） ──
TAVILY_MAX_RESULTS = 20        # Tavily API 单次最大条数（也是 max_results clamp 上限）
DEDUP_SIM_THRESHOLD = 0.95     # 内容级去重阈值（difflib 相似度，只删真转载）
MAX_PER_SITE = 3               # 同站点最多保留条数（软约束，可配）
SEARCH_CACHE_TTL = 300.0       # 引擎结果缓存有效期（秒）
SEARCH_CACHE_MAX = 128         # 引擎结果缓存 LRU 上限
CONTENT_MIN_LEN = 300          # content 低于此长度触发正文补全
FETCH_TIMEOUT = 6              # 单条正文抓取超时（秒）
FETCH_MAX_LEN = 800            # 补全文本截断字符数（token 优化，控制进入上下文的正文体积）
FETCH_MIN_LEN = 100            # 抓取文本低于此长度视为失败（JS 渲染页等）
ENHANCE_MAX_ITEMS = 3          # 单次最多并行补全多少条正文
QUALITY_BOOST_TOP = 2          # 质量源保底最多补入条数
QUALITY_SITES = [              # 质量源域名名单（社科场景默认值，可按领域增改）
    "cnki.net",        # 知网
    "cssn.cn",         # 中国社会科学院
    "gov.cn",          # 政府机构
    "edu.cn",          # 教育机构
    "people.com.cn",   # 人民网
    "xinhuanet.com",   # 新华网
    "qstheory.cn",     # 求是网
    "gmw.cn",          # 光明网
]

# ── LLM 整理层（重排结果 → DeepSeek 去噪精简，2026-08-29 新增） ──
LLM_API_URL = os.environ.get("SMART_SEARCH_LLM_API_URL", "https://api.deepseek.com/chat/completions").strip()
LLM_API_KEY = os.environ.get("SMART_SEARCH_LLM_API_KEY", "").strip()
LLM_MODEL = os.environ.get("SMART_SEARCH_LLM_MODEL", "deepseek-chat").strip()
LLM_TIMEOUT = 60               # LLM 请求超时（秒）: v4-flash 是推理模型, 长输入耗时更长
LLM_RETRIES = 1                # 超时/5xx 重试次数（整理失败最终仍降级为列表）
LLM_MAX_RESULTS = 10           # 送入 LLM 的结果条数上限
LLM_MAX_TOKENS = 4096          # 关键: 推理模型的 reasoning token 也计入此上限,
                               #  给 1024 时长文本的思考会吃满预算导致 content 为空 → 静默降级
LLM_TOKENS_RETRY = 3           # content 为空(finish_reason=length)时按此倍数放大预算重试一次
LLM_CONTENT_CHARS = FETCH_MAX_LEN  # 每条结果送入 LLM 的正文字符数（与正文补全长度对齐,
                                   #  原先硬编码 300 会把补全抓来的正文又截掉）
LLM_THINKING = os.environ.get("SMART_SEARCH_LLM_THINKING", "0").strip().lower() in ("1", "true", "yes", "on")
                               # 默认关闭思考: 整理任务不需要长推理, 关闭后延迟 ~14s → ~2s
LLM_SYSTEM_PROMPT = (          # 纯常量系统提示词; 变量(query+结果)全部在用户消息
    "你是文档整理者。根据检索关键词对给定的联网检索结果进行整理，去除噪音、"
    "合并重复表述、精简冗余，只基于给定结果作答，不编造内容；论断后标注来源"
    "编号（如 [1]）；若检索结果与关键词无关，如实说明。\n"
    "每条结果都带发布时间标记（无发布时间的显示为无发布时间）。用户消息开头给出了当前时间："
    "当查询含“今天/最新/近期/本周”等时效要求时，先核对各条发布时间是否落在要求范围内，"
    "把不在范围内的条目归入“日期不符”段落，不与当期内容混排；"
    "标为无发布时间的条目按内容本身陈述，不称其为最新。\n\n"
    "输出严格为以下两部分，不输出任何其他内容：\n"
    "## 整理\n<整理后的内容>\n"
    "## 推荐关键词\n<3~5 个适合进一步探究的关键词，顿号分隔>"
)

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("smart-search")

if not TAVILY_API_KEY:
    logger.error("未配置 TAVILY_API_KEY。它是最低要求：Exa / 知乎都是可选的，但一个引擎都没有就搜不了。见 .env.example")
if not LLM_API_KEY:
    logger.warning("未配置 SMART_SEARCH_LLM_API_KEY，LLM 整理层将降级为返回原始 JSON 列表")

server = Server("smart-search")

# 复用连接的 Session（线程安全，内部连接池）
_http = requests.Session()

# ── BGE 就绪状态（TTL 缓存，避免每次调用都探测） ──
_bge_ready_until = 0.0


async def _wait_for_bge() -> bool:
    """等待重排服务就绪。就绪状态带 TTL，超时后重新探测（服务可能被回收）。"""
    global _bge_ready_until
    if _bge_ready_until > time.monotonic():
        return True
    health_url = RERANK_URL.replace("/v1/rerank", "/health")
    # 重排非必需时只探 2 秒，避免没部署重排服务的机器每次搜索白等 8 秒
    max_attempt = BGE_WAIT if RERANK_REQUIRED else min(BGE_WAIT, 2)
    for attempt in range(max_attempt):
        try:
            await asyncio.to_thread(_http.get, health_url, timeout=2)
            _bge_ready_until = time.monotonic() + BGE_READY_TTL
            return True
        except requests.RequestException:
            if attempt == 0:
                logger.warning("等待 BGE(rerank) 就绪，最多 %ss...", max_attempt)
            elif attempt % 5 == 4:
                logger.info("BGE(rerank) 等待中... %ss", attempt + 1)
            await asyncio.sleep(1)
    logger.error("BGE(rerank) 连接超时: %s", RERANK_URL)
    return False


async def _post_json(url: str, payload: dict, timeout: float, retries: int, desc: str,
                     headers: dict | None = None) -> dict:
    """POST JSON，带指数退避重试。重试耗尽后抛出最后一次异常。"""
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        try:
            resp = await asyncio.to_thread(_http.post, url, json=payload, timeout=timeout, headers=headers)
            resp.raise_for_status()
            return resp.json()
        except requests.RequestException as e:
            last_exc = e
            if attempt < retries:
                wait = 0.5 * (2 ** attempt)
                logger.warning("[%s] 请求失败(第%s次): %s，%.1fs 后重试", desc, attempt + 1, e, wait)
                await asyncio.sleep(wait)
    raise last_exc  # type: ignore[misc]


# ── 搜索引擎（Tavily） ────────────────────────────────────
async def tavily_search(query: str, max_results: int = 10, days: int = 0,
                        topic: str = "general") -> list[dict]:
    """调用 Tavily API。days 只在 topic="news" 下生效（Tavily 限制）:
    general 模式会静默忽略 days 并返回无发布时间的聚合页, 故只在 news 下带该参数。"""
    exhausted, used, limit = _quota_exhausted("tavily")
    if exhausted:
        logger.warning("[Tavily] 本月配额已用尽（%d/%d credits），跳过", used, limit)
        return []
    params = {
        "api_key": TAVILY_API_KEY,
        "query": query,
        "max_results": min(max_results, TAVILY_MAX_RESULTS),
        "search_depth": "advanced",
        "topic": topic,
        "include_answer": False,
        "include_raw_content": False,
    }
    if topic == "news" and days > 0:
        params["days"] = days
    data = await _post_json(TAVILY_SEARCH_URL, params, TAVILY_TIMEOUT, TAVILY_RETRIES, "Tavily")
    results = data.get("results") or []
    if not results:
        return []
    _quota_consume("tavily", 2)
    return results


# ── 搜索引擎（Exa / 知乎，2026-11-19 新增） ───────────────────────
def _read_windows_credential(target: str) -> str | None:
    """用 ctypes 直读 Windows 凭据管理器（零依赖）。非 Windows / 读不到返回 None。"""
    if os.name != "nt" or wintypes is None:
        return None
    class _CREDENTIAL(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD), ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR), ("Comment", wintypes.LPWSTR),
            ("LastWritten", wintypes.FILETIME), ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)), ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD), ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR), ("UserName", wintypes.LPWSTR),
        ]
    try:
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        advapi32.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                       ctypes.POINTER(ctypes.POINTER(_CREDENTIAL))]
        advapi32.CredReadW.restype = wintypes.BOOL
        pcred = ctypes.POINTER(_CREDENTIAL)()
        if not advapi32.CredReadW(target, 1, 0, ctypes.byref(pcred)):
            return None
        try:
            size = pcred.contents.CredentialBlobSize
            blob = ctypes.string_at(pcred.contents.CredentialBlob, size)
        finally:
            advapi32.CredFree(pcred)
        for enc in ("utf-8", "utf-16-le"):
            try:
                s = blob.decode(enc).rstrip("\x00")
                if s and s.isprintable():
                    return s
            except UnicodeDecodeError:
                continue
    except Exception as e:
        logger.warning("读取 Windows 凭据失败 (%s): %s", target, e)
    return None


def _exa_key() -> str:
    """Exa key: 环境变量优先，其次 Windows 凭据管理器（明文不落盘）。"""
    return EXA_API_KEY or (_read_windows_credential(EXA_CRED_TARGET) or "")


def _zhihu_secret() -> str:
    """知乎 access secret：环境变量优先（跨平台），其次 Windows 凭据管理器。"""
    return ZHIHU_ACCESS_SECRET or (_read_windows_credential(ZHIHU_CRED_TARGET) or "")


def _brave_key() -> str:
    """Brave key：环境变量优先（跨平台），其次 Windows 凭据管理器。"""
    return os.environ.get("BRAVE_API_KEY", "").strip() or (
        _read_windows_credential(BRAVE_CRED_TARGET) or ""
    )


def _quota_state(engine: str) -> dict:
    """读指定引擎当前周期用量；跨周期、文件异常、未知引擎都按 0 处理。"""
    rule = QUOTA_RULES.get(engine)
    if not rule:
        return {"period": "", "used": 0}
    period = datetime.now().strftime(
        "%Y-%m" if rule["period"] == "month" else "%Y-%m-%d"
    )
    try:
        with open(QUOTA_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        entry = data.get(engine) if isinstance(data, dict) else None
        if not isinstance(entry, dict) or entry.get("period") != period:
            return {"period": period, "used": 0}
        used = max(0.0, float(entry.get("used", 0)))
        if rule["unit"] == "usd":
            used = round(used, 4)
        elif used.is_integer():
            used = int(used)
        return {"period": period, "used": used}
    except Exception:
        return {"period": period, "used": 0}


def _quota_consume(engine: str, amount: float = 1) -> None:
    """成功后累计用量并原子落盘；未知引擎或写入失败均不影响检索。"""
    rule = QUOTA_RULES.get(engine)
    if not rule:
        return
    period = datetime.now().strftime(
        "%Y-%m" if rule["period"] == "month" else "%Y-%m-%d"
    )
    with _quota_lock:
        try:
            with open(QUOTA_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                data = {}
        except Exception:
            data = {}
        entry = data.get(engine)
        used = 0.0
        if isinstance(entry, dict) and entry.get("period") == period:
            try:
                used = max(0.0, float(entry.get("used", 0)))
            except (TypeError, ValueError):
                used = 0.0
        try:
            delta = max(0.0, float(amount))
        except (TypeError, ValueError):
            delta = 0.0
        used = round(used + delta, 4)
        if rule["unit"] != "usd" and used.is_integer():
            used = int(used)
        data[engine] = {"period": period, "used": used}
        try:
            QUOTA_FILE.parent.mkdir(parents=True, exist_ok=True)
            tmp = QUOTA_FILE.with_name(QUOTA_FILE.name + ".tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, QUOTA_FILE)
        except Exception as exc:
            logger.warning("[Quota] %s 状态写入失败: %s", engine, exc)


def _quota_exhausted(engine: str) -> tuple[bool, float, float]:
    """返回 (是否用尽, 当前周期已用, 上限)；未知引擎恒为未用尽。"""
    rule = QUOTA_RULES.get(engine)
    if not rule:
        return False, 0.0, 0.0
    state = _quota_state(engine)
    used = float(state["used"])
    limit = float(rule["limit"])
    return used >= limit, used, limit


async def exa_search(query: str, max_results: int = 10, days: int = 0,
                     topic: str = "general") -> list[dict]:
    """调用 Exa /search。业务错误不重试（retries=0），失败由 search_all_engines 隔离。"""
    exhausted, used, limit = _quota_exhausted("exa")
    if exhausted:
        logger.warning("[Exa] 本月配额已用尽（%.4f/%.2f USD），跳过", used, limit)
        return []
    key = _exa_key()
    if not key:
        logger.warning("[Exa] 未读到 API key（环境变量与凭据管理器均无）")
        return []
    payload = {
        "query": query,
        "numResults": min(max_results, 100),
        "type": "auto",
        "contents": {"text": {"maxCharacters": 800}},
    }
    if days > 0:
        payload["startPublishedDate"] = (datetime.now() - timedelta(days=days)).isoformat()
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    try:
        data = await _post_json(EXA_SEARCH_URL, payload, EXA_TIMEOUT, 0, "Exa", headers=headers)
    except requests.HTTPError as exc:
        if exc.response is not None and exc.response.status_code == 402:
            logger.warning(
                "[Exa] 免费额度已耗尽（HTTP 402），本月剩余调用将全部失败，等下月额度重置"
            )
            return []
        raise
    cost = (data.get("costDollars") or {}).get("total")
    try:
        cost_value = max(0.0, float(cost or 0))
    except (TypeError, ValueError):
        cost_value = 0.0
    results = [
        {
            "title": r.get("title") or "",
            "url": r.get("url") or "",
            "content": r.get("text") or "",
            "published_date": r.get("publishedDate") or "",
        }
        for r in (data.get("results") or [])
    ]
    charge = cost_value if results else 0.0
    if results:
        _quota_consume("exa", charge)
    logger.info("Exa 返回 %d 条 (costDollars.total=%s，本月 %.4f/%.2f USD)",
                len(results), cost, used + charge, limit)
    return results


async def zhihu_search(query: str, max_results: int = 10, days: int = 0,
                       topic: str = "general") -> list[dict]:
    """调用知乎开放平台 zhihu_search（GET）。Count 硬上限 10；Code!=0 视为业务错误，不重试。"""
    exhausted, used, limit = _quota_exhausted("zhihu")
    if exhausted:
        logger.warning("[Zhihu] 今日配额已用尽（%d/%d），跳过", used, limit)
        return []
    secret = _zhihu_secret()   # 每次调用现取，不缓存
    if not secret:
        logger.warning("[Zhihu] 未读到凭据（环境变量 ZHIHU_ACCESS_SECRET 与凭据管理器均无）")
        return []
    params = {"Query": query, "Count": min(max_results, 10)}
    headers = {
        "Authorization": f"Bearer {secret}",
        "X-Request-Timestamp": str(int(time.time())),
    }
    resp = await asyncio.to_thread(
        _http.get, ZHIHU_SEARCH_URL, params=params, headers=headers, timeout=ZHIHU_TIMEOUT
    )
    resp.raise_for_status()
    data = resp.json()
    code = data.get("Code")
    if code != 0:
        # 30001=额度/频率限制, 20001=鉴权失败: 都不重试、不兜底
        logger.warning("[Zhihu] 业务错误 Code=%s Message=%s", code, data.get("Message"))
        return []
    items = (data.get("Data") or {}).get("Items") or []
    results = [
        {
            "title": it.get("Title") or "",
            "url": it.get("Url") or "",
            "content": it.get("ContentText") or "",
            "published_date": "",
        }
        for it in items
    ]
    if results:
        _quota_consume("zhihu", 1)
    logger.info("Zhihu 返回 %d 条", len(results))
    return results


async def brave_search(query: str, max_results: int = 10, days: int = 0,
                       topic: str = "general") -> list[dict]:
    """调用 Brave Web Search API（GET）。失败只记 warning，不重试。"""
    key = _brave_key()
    if not key:
        logger.warning("[Brave] 未读到凭据（环境变量 BRAVE_API_KEY 与凭据管理器均无）")
        return []
    exhausted, used, limit = _quota_exhausted("brave")
    if exhausted:
        logger.warning(
            "[Brave] 本月配额已用尽（%g/%g），跳过本次检索，等下月额度",
            used, limit,
        )
        return []
    params = {"q": query, "count": min(max_results, 20)}
    if _is_cjk_query(query):
        params["search_lang"] = "zh-hans"
        params["country"] = "CN"
    freshness = {1: "pd", 7: "pw", 30: "pm", 365: "py"}.get(days)
    if freshness:
        params["freshness"] = freshness
    headers = {
        "X-Subscription-Token": key,
        "Accept": "application/json",
    }
    try:
        resp = await asyncio.to_thread(
            _http.get, BRAVE_SEARCH_URL, params=params, headers=headers,
            timeout=BRAVE_TIMEOUT,
            proxies={"http": BRAVE_PROXY, "https": BRAVE_PROXY} if BRAVE_PROXY else None,
        )
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:
        logger.warning("[Brave] 请求失败: %s", exc)
        return []
    items = (data.get("web") or {}).get("results") or []
    results = [
        {
            "title": it.get("title") or "",
            "url": it.get("url") or "",
            "content": it.get("description") or "",
            "published_date": it.get("age") or "",
        }
        for it in items
    ]
    if results:
        _quota_consume("brave", 1)
    logger.info("Brave 返回 %d 条（本月 %g/%g）",
                len(results), used + (1 if results else 0), limit)
    return results


# ── 多源合并（URL 规范化去重 + 引擎轮转交错） ───────────────────────
_DROP_QUERY_KEYS = {"ref", "from", "spm"}


def _normalize_url(url: str) -> str:
    """URL 规范化做去重 key: 小写 scheme/host、去 www.、去尾斜杠、丢 utm_*/ref/from/spm。"""
    try:
        p = urlparse((url or "").strip())
        scheme = p.scheme.lower()
        host = p.netloc.lower()
        if not scheme and not host:      # 空串 / 纯路径: 不做去重键
            return ""
        if host.startswith("www."):
            host = host[4:]
        path = p.path.rstrip("/")
        kept = []
        for pair in p.query.split("&"):
            if not pair:
                continue
            k = pair.split("=", 1)[0].lower()
            if k.startswith("utm_") or k in _DROP_QUERY_KEYS:
                continue
            kept.append(pair)
        query = "&".join(kept)
        return f"{scheme}://{host}{path}" + (f"?{query}" if query else "")
    except Exception:
        return (url or "").strip()


def merge_dedupe(results: list[dict]) -> list[dict]:
    """保序去重（先出现者保留），空 url 丢弃。"""
    seen: set[str] = set()
    out: list[dict] = []
    for r in results:
        key = _normalize_url(r.get("url", "") or "")
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(r)
    return out


def _engine_fingerprint() -> tuple:
    """可用引擎指纹: 配置变化时旧缓存自动失效（凭据读不到按不可用计）。"""
    return (bool(TAVILY_API_KEY), bool(_exa_key()),
            bool(_zhihu_secret()), bool(_brave_key()))


async def search_all_engines(query: str, max_results: int = 10, days: int = 0,
                             topic: str = "general", include_zhihu: bool = True) -> list[dict]:
    """可用引擎并发搜索 → 逐源去重 → 轮转交错 → 全局去重 → 截断候选池。
    单源异常只记 warning 并计为空，不影响其余源。"""
    engines: list[tuple[str, object]] = []
    if TAVILY_API_KEY:
        engines.append(("Tavily", tavily_search))
    if _exa_key():
        engines.append(("Exa", exa_search))
    if include_zhihu and _zhihu_secret():
        engines.append(("Zhihu", zhihu_search))
    if _brave_key():
        engines.append(("Brave", brave_search))
    if not engines:
        logger.warning("无可用搜索引擎（Tavily/Exa/知乎/Brave 均未配置）")
        return []

    outcomes = await asyncio.gather(
        *(fn(query, max_results, days, topic) for _, fn in engines),
        return_exceptions=True,
    )
    per_engine: list[list[dict]] = []
    for (name, _), out in zip(engines, outcomes):
        if isinstance(out, BaseException):
            logger.warning("[%s] 失败: %s", name, out)
            per_engine.append([])
            continue
        items = merge_dedupe(out or [])
        logger.info("[%s] 返回 %d 条", name, len(items))
        per_engine.append(items)

    # 引擎轮转交错: 各源轮流取 1 条，保证单源强势时不挤占其他源；交叉去重
    seen: set[str] = set()
    interleaved: list[dict] = []
    depth = max((len(x) for x in per_engine), default=0)
    for i in range(depth):
        for items in per_engine:
            if i >= len(items):
                continue
            key = _normalize_url(items[i].get("url", "") or "")
            if not key or key in seen:
                continue
            seen.add(key)
            interleaved.append(items[i])

    merged = merge_dedupe(interleaved)
    return merged[:min(len(merged), max_results * MAX_POOL_FACTOR)]


# ── 引擎结果缓存（LRU + TTL） ────────────────────────────────────
_search_cache: OrderedDict[tuple, tuple[float, list[dict]]] = OrderedDict()


def _get_cached(query: str, max_results: int, days: int, topic: str) -> list[dict] | None:
    """命中且未过期返回结果深拷贝；否则 None。key 拼引擎指纹，配置变化即失效。"""
    key = (query, max_results, days, topic) + _engine_fingerprint()
    hit = _search_cache.get(key)
    if hit is None:
        return None
    expire_ts, cached = hit
    if time.monotonic() > expire_ts:
        _search_cache.pop(key, None)
        return None
    _search_cache.move_to_end(key)
    return copy.deepcopy(cached)


def _set_cached(query: str, max_results: int, days: int, topic: str, value: list[dict]) -> None:
    key = (query, max_results, days, topic) + _engine_fingerprint()
    _search_cache[key] = (time.monotonic() + SEARCH_CACHE_TTL, value)
    _search_cache.move_to_end(key)
    while len(_search_cache) > SEARCH_CACHE_MAX:
        _search_cache.popitem(last=False)


# ── BGE 重排 ─────────────────────────────────────────────────────
async def rerank_documents(query: str, documents: list[dict], top_n: int | None = None) -> list[dict]:
    """调用本地 BGE 重排。文档截断(500字) + 分批(5条/批)发送，合并后按分数排序。
    top_n=None 时返回全部，否则只返回 top_n 个。服务不可用返回 []。"""
    if not documents:
        return []
    if not await _wait_for_bge():
        return []

    ranked: list[dict] = []
    for i in range(0, len(documents), RERANK_BATCH):
        batch = documents[i:i + RERANK_BATCH]
        texts = [d["text"][:RERANK_TRUNCATE] for d in batch]
        data = await _post_json(
            RERANK_URL,
            {"model": RERANK_MODEL, "query": query, "documents": texts},
            BGE_TIMEOUT, BGE_RETRIES, "BGE-rerank",
        )
        for item in data.get("results", []):
            idx = int(item["index"])
            doc = batch[idx]
            ranked.append({
                "score": round(float(item["relevance_score"]), 4),
                "title": doc.get("title", ""),
                "url": doc.get("url", ""),
                "content": doc["text"],
                "published_date": doc.get("published_date", ""),
            })
    ranked.sort(key=lambda x: x["score"], reverse=True)
    if top_n is not None:
        ranked = ranked[:top_n]
    for i, r in enumerate(ranked, 1):
        r["rank"] = i
    return ranked


# ── 净化：内容级去重 + 站点约束 ──────────────────────────────────
def _site_of(url: str) -> str:
    """从 URL 提取域名（去 www. 前缀）。异常返回空串。"""
    try:
        host = urlparse(url).netloc.lower()
        return host[4:] if host.startswith("www.") else host
    except Exception:
        return ""


async def dedup_content_and_site(ranked: list[dict]) -> list[dict]:
    """内容级去重 + 站点约束。输入按 score 降序，返回净化后列表。
    去重用 difflib 文本相似度（相似度 > 0.95 视为转载），无外部依赖、无降级分支。"""
    kept_texts: list[str] = []
    keep: list[dict] = []
    site_count: dict[str, int] = {}
    for r in ranked:
        text = r["content"][:RERANK_TRUNCATE]
        site = _site_of(r.get("url", ""))
        if any(difflib.SequenceMatcher(None, text, t).ratio() > DEDUP_SIM_THRESHOLD
               for t in kept_texts):
            continue
        if site and site_count.get(site, 0) >= MAX_PER_SITE:
            continue
        keep.append(r)
        kept_texts.append(text)
        if site:
            site_count[site] = site_count.get(site, 0) + 1
    return keep


# ── 质量源保底（2026-08-16 新增） ────────────────────────────────
def _is_quality_site(url: str) -> bool:
    """域名（或其父域）命中质量源名单。"""
    site = _site_of(url)
    if not site:
        return False
    return any(site == s or site.endswith("." + s) for s in QUALITY_SITES)


def quality_boost(ranked: list[dict], kept: list[dict]) -> list[dict]:
    """从被过滤/截断的结果中补入质量源条目（最多 QUALITY_BOOST_TOP 条，置于尾部）。
    主结果 rank 保持不变；保底条目 rank 从主结果最大 rank 续编（内容去重可能造成主结果
    rank 空洞，续编保证 rank 全局唯一）。不修改任何已有条目的 score。"""
    kept_ids = {id(k) for k in kept}
    boosts = [r for r in ranked if id(r) not in kept_ids and _is_quality_site(r.get("url", ""))]
    boosts.sort(key=lambda r: r["score"], reverse=True)
    base = max((r.get("rank", i + 1) for i, r in enumerate(kept)), default=0)
    result = list(kept)
    for i, r in enumerate(boosts[:QUALITY_BOOST_TOP]):
        r["source_boost"] = True
        r["rank"] = base + i + 1
        result.append(r)
    return result


# ── 正文补全（2026-08-16 新增） ──────────────────────────────────
class _TextParser(HTMLParser):
    """剥离 script/style/nav/header/footer，拼接段落 <p> 文本。"""

    _SKIP_TAGS = {"script", "style", "nav", "header", "footer", "iframe", "noscript"}

    def __init__(self):
        super().__init__()
        self.skip_depth = 0
        self.parts: list[str] = []
        self.in_para = False

    def handle_starttag(self, tag, attrs):
        if tag in self._SKIP_TAGS:
            self.skip_depth += 1
        elif tag == "p" and not self.skip_depth:
            self.in_para = True

    def handle_endtag(self, tag):
        if tag in self._SKIP_TAGS:
            if self.skip_depth:
                self.skip_depth -= 1
        elif tag == "p" and self.in_para:
            self.parts.append("\n")
            self.in_para = False

    def handle_data(self, data):
        if not self.skip_depth and self.in_para:
            t = data.strip()
            if t:
                self.parts.append(t)


def _extract_text(html: str) -> str:
    """从 HTML 提取正文段落文本（标准库实现，无外部依赖）。"""
    parser = _TextParser()
    try:
        parser.feed(html[:200_000])
    except Exception:
        return ""
    return "".join(parser.parts).strip()


async def fetch_content(url: str) -> str | None:
    """抓取网页并提取正文。失败/正文过短返回 None（降级保留原 content）。"""
    try:
        u = urlparse(url)
        if u.scheme not in ("http", "https"):
            return None
        resp = await asyncio.to_thread(
            _http.get, url, timeout=FETCH_TIMEOUT,
            headers={"User-Agent": "Mozilla/5.0 (compatible; SmartSearch/1.0)"},
        )
        resp.raise_for_status()
        if not resp.encoding or resp.encoding.lower() == "iso-8859-1":
            resp.encoding = resp.apparent_encoding or "utf-8"
        text = _extract_text(resp.text)
        if len(text) < FETCH_MIN_LEN:
            return None
        return text[:FETCH_MAX_LEN]
    except Exception as e:
        logger.debug("正文抓取失败 %s: %s", url, e)
        return None


async def enhance_contents(results: list[dict]) -> int:
    """对 content 过短的前 3 条并行抓取补全。返回成功补全条数。"""
    targets = [r for r in results if len(r.get("content", "")) < CONTENT_MIN_LEN][:ENHANCE_MAX_ITEMS]
    if not targets:
        return 0
    fetched = await asyncio.gather(*(fetch_content(r["url"]) for r in targets))
    n = 0
    for r, full in zip(targets, fetched):
        if full:
            r["content"] = full
            n += 1
    return n


# ── LLM 整理（2026-08-29 新增；整理结果随引擎缓存同 TTL 缓存） ────
_llm_cache: OrderedDict[tuple, tuple[float, str]] = OrderedDict()


async def _llm_once(messages: list[dict], max_tokens: int) -> tuple[str, str]:
    """单次 LLM 调用，返回 (text, finish_reason)。
    thinking 关闭参数被服务端拒绝(400/422)时自动去掉该参数重试一次。"""
    payload = {
        "model": LLM_MODEL,
        "messages": messages,
        "temperature": 0.3,
        "max_tokens": max_tokens,
    }
    if not LLM_THINKING:
        payload["thinking"] = {"type": "disabled"}
    headers = {"Authorization": f"Bearer {LLM_API_KEY}"}
    try:
        data = await _post_json(LLM_API_URL, payload, LLM_TIMEOUT, LLM_RETRIES, "LLM", headers=headers)
    except requests.HTTPError as e:
        if "thinking" in payload and getattr(e.response, "status_code", None) in (400, 422):
            logger.warning("LLM 不接受 thinking 参数, 回退默认思考模式")
            payload.pop("thinking", None)
            data = await _post_json(LLM_API_URL, payload, LLM_TIMEOUT, LLM_RETRIES, "LLM", headers=headers)
        else:
            raise
    choice = (data.get("choices") or [{}])[0]
    usage = data.get("usage") or {}
    finish = choice.get("finish_reason") or ""
    text = ((choice.get("message") or {}).get("content") or "").strip()
    logger.info("LLM 整理: finish=%s content=%d字 completion_tokens=%s max_tokens=%d",
                finish, len(text), usage.get("completion_tokens"), max_tokens)
    return text, finish


async def llm_synthesize(query: str, results: list[dict],
                         cache_key: tuple | None = None) -> tuple[str | None, str]:
    """第④级: 把 query + 重排后的结果交给 DeepSeek 去噪精简。
    返回 (整理文本, 失败原因): 成功时失败原因为 ""，失败时文本为 None（降级为 JSON 列表）。
    cache_key 非 None 时结果参与 TTL 缓存（重复 query 不重复付费）。"""
    if not results:
        return None, "无候选结果"
    if not LLM_API_KEY:
        return None, "未配置 LLM_API_KEY"
    if cache_key is not None:
        hit = _llm_cache.get(cache_key)
        if hit is not None:
            expire_ts, cached_text = hit
            if time.monotonic() <= expire_ts:
                _llm_cache.move_to_end(cache_key)
                return cached_text, ""
            _llm_cache.pop(cache_key, None)

    top = results[:LLM_MAX_RESULTS]
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    lines = []
    for n, r in enumerate(top, 1):
        date = (r.get("published_date") or "").strip()
        stamp = f"（发布时间：{date}）" if date else "（无发布时间）"
        lines.append(f"[{n}] {stamp} {r.get('title', '')} — {(r.get('content') or '')[:LLM_CONTENT_CHARS]}")
    user_msg = f"当前时间：{now}（北京时间）\n检索关键词：{query}\n\n检索结果：\n" + "\n".join(lines)
    messages = [
        {"role": "system", "content": LLM_SYSTEM_PROMPT},
        {"role": "user", "content": user_msg},
    ]
    try:
        text, finish = await _llm_once(messages, LLM_MAX_TOKENS)
        if not text and finish == "length":
            # 长文本典型症状: reasoning token 吃满预算, content 为空。
            # 放大预算重试一次；仍失败则降级并把原因回传（不再静默）。
            logger.warning("LLM 输出被截断(finish=length 且 content 为空), 预算放大 %s 倍重试",
                           LLM_TOKENS_RETRY)
            text, finish = await _llm_once(messages, LLM_MAX_TOKENS * LLM_TOKENS_RETRY)
    except Exception as e:
        logger.warning("LLM 整理失败, 降级为列表输出: %s", e)
        return None, f"{type(e).__name__}: {e}"
    if not text:
        logger.warning("LLM 返回空内容(finish=%s), 降级为列表输出", finish)
        return None, f"空内容 (finish_reason={finish or 'unknown'})"
    # 轻量格式兜底: LLM 漏掉节标题时补齐
    if "## 整理" not in text:
        text = f"## 整理\n{text}"
    if "## 推荐关键词" not in text:
        text += "\n\n## 推荐关键词\n（无）"
    # 来源对照表只保留被引用的编号（LLM 未引用任何编号时退回全部）
    cited = sorted({n for n in (int(m) for m in re.findall(r"\[(\d+)\]", text))
                    if 1 <= n <= len(top)})
    shown = cited or list(range(1, len(top) + 1))
    sources = "\n".join(f"[{n}] {top[n - 1].get('title', '')} — {top[n - 1].get('url', '')}"
                        for n in shown)
    text = f"{text}\n\n## 来源\n{sources}"

    if cache_key is not None:
        _llm_cache[cache_key] = (time.monotonic() + SEARCH_CACHE_TTL, text)
        _llm_cache.move_to_end(cache_key)
        while len(_llm_cache) > SEARCH_CACHE_MAX:
            _llm_cache.popitem(last=False)
    return text, ""


# ── 公共小工具 ────────────────────────────────────────────────────
def clean_content(text: str) -> str:
    """清洗 Tavily 提取的网页正文噪音：表格残留、面包屑、全角空格、连续空行。"""
    lines = []
    for raw in text.split("\n"):
        line = raw.strip().replace("　", "")
        # 表格噪音: 竖线密集(>=2 个 |) 或纯装饰线(仅由 - | 组成)
        if line.count("|") >= 2:
            continue
        if line and set(line) <= set("-|"):
            continue
        # 面包屑导航行(含 >> 的短行)
        if ">>" in line and len(line) < 80:
            continue
        lines.append(line)
    # 压缩连续空行
    out: list[str] = []
    blank = False
    for l in lines:
        if not l:
            if not blank:
                out.append(l)
            blank = True
        else:
            out.append(l)
            blank = False
    return "\n".join(out).strip()


def _is_cjk_query(query: str) -> bool:
    """查询是否以中文为主：汉字占非空白字符 >= 15%。

    用于 _smart_search 的双路径分流：
      - 中文查询 -> 多源并发 + BGE 重排（本机 BGE 对中文打分可靠）
      - 英文查询 -> 英文直搜（Tavily+Exa+Brave，跳过 BGE，保留引擎原始相关性排序）
    背景（2026-11-19 实测）：本机 BGE 部署对英文 query 系统性低分，同一批
    Exa 返回的 Anthropic/OpenAI 官方文档，英文 query 打分 -0.5~-2.9（全被
    min_score 过滤），中文 query 反而 0.5~1.8。而 Exa 英文原始排序本身很准
    （前三条常是官方一手文档），故英文查询直出不重排更可靠。
    """
    q = "".join(ch for ch in (query or "") if not ch.isspace())
    if not q:
        return False
    cjk = sum(1 for ch in q if "一" <= ch <= "鿿")
    return cjk / len(q) >= 0.15


def _build_documents(raw_results: list[dict]) -> list[dict]:
    """从引擎结果中提取有正文的文档（正文经 clean_content 清洗，同时作用于重排打分与返回内容）。"""
    documents = []
    for r in raw_results:
        text = clean_content(r.get("content", ""))
        if text:
            documents.append({"text": text, "title": r.get("title", ""), "url": r.get("url", ""),
                              "published_date": r.get("published_date") or ""})
    return documents


def _as_bool(value, default: bool) -> bool:
    """宽松解析布尔参数；未识别值回退 default。"""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off"):
        return False
    return default


def _clamp_int(value, default: int, lo: int, hi: int) -> int:
    """int 参数校验，非法/越界自动归位。"""
    try:
        v = int(value)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, v))


def _clamp_float(value, default: float, lo: float = -1e9, hi: float = 1e9) -> float:
    """float 参数校验，非法 / 越界 / NaN 自动归位。

    2026-11-01 修：原来只做 float() 转换、不夹范围。min_score 传 -999 等于「全留」，
    传 1e9 等于「全丢」，两种情况都不报错，只表现为「没过滤」或「结果为空」，很难查。
    BGE rerank 分是 logits 尺度（实测正常区间约 -15 ~ +15），±100 已经足够宽。
    """
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    if v != v:                      # NaN：和任何数比较都是 False，会静默清空结果
        logger.warning("参数 %r 是 NaN，按默认值 %g 处理", value, default)
        return default
    if v < lo or v > hi:
        clamped = max(lo, min(hi, v))
        logger.warning("参数 %g 越界 [%g, %g]，按 %g 处理", v, lo, hi, clamped)
        return clamped
    return v


def _text(payload: dict | list) -> list[types.TextContent]:
    return [types.TextContent(type="text", text=json.dumps(payload, ensure_ascii=False))]


# ── 各工具实现 ────────────────────────────────────────────────────
async def _smart_search(args: dict) -> list[types.TextContent]:
    """统一搜索工具（原 smart_search / deep_search / rag_search 合并）。"""
    query = str(args["query"]).strip()
    max_results = _clamp_int(args.get("max_results"), 5, 1, TAVILY_MAX_RESULTS)
    top_k = _clamp_int(args.get("top_k"), 3, 1, max_results)
    days = _clamp_int(args.get("days"), 0, 0, 365)
    min_score = _clamp_float(args.get("min_score"), 0.3, -100.0, 100.0)   # 默认 0.3：只保留强相关（rerank 分数为 logits 尺度）
    synthesize = _as_bool(args.get("synthesize"), True)

    # 检索模式: news 才有发布时间与时效过滤, general 适合深度/非新闻内容
    topic_arg = str(args.get("topic") or "auto").strip().lower()
    if topic_arg not in ("auto", "general", "news"):
        topic_arg = "auto"
    topic = "news" if (topic_arg == "news" or (topic_arg == "auto" and days > 0)) else "general"

    # 查询语言分流：英文查询走「英文直搜」（Tavily+Exa，跳过 BGE 重排）。
    # 本机 BGE 对英文 query 打分系统性偏低，Exa 原始排序反而更准，详见 _is_cjk_query。
    english_direct = not _is_cjk_query(query)
    # 没有重排分数时走这条分支：英文直搜（BGE 对英文打分系统性偏低）或重排服务不可用
    no_rerank = english_direct

    # 引擎层缓存（键: query/max_results/days/topic；命中跳过外部 API）
    cache_key = (query, max_results, days, topic)
    cached = _get_cached(query, max_results, days, topic)
    if cached is not None:
        raw_results = cached
        cache_hit = True
    else:
        raw_results = await search_all_engines(query, max_results, days, topic,
                                               include_zhihu=not english_direct)
        if not raw_results:
            return _text({"error": "搜索工具无该结果"})
        _set_cached(query, max_results, days, topic, raw_results)
        cache_hit = False

    documents = _build_documents(raw_results)
    if not documents:
        return _text({"error": "搜索工具无该结果"})

    if english_direct:
        # 英文直搜：保留引擎原始顺序（Exa/Tavily 的相关性排序），跳过 BGE。
        # 结构对齐 rerank_documents 的产出，但不带 score —— 下游 dedup/LLM 都不依赖它。
        ranked = [{
            "title": d.get("title", ""),
            "url": d.get("url", ""),
            "content": d["text"],
            "published_date": d.get("published_date", ""),
        } for d in documents]
        for i, r in enumerate(ranked, 1):
            r["rank"] = i
        logger.info("[EN直搜] 跳过 BGE 重排，按引擎原始顺序处理 %d 条", len(ranked))
    else:
        # 全量精排，再按相关性过滤（不限定 top_n，保证 min_score 判断真正覆盖所有结果）
        ranked = await rerank_documents(query, documents, top_n=None)
        if not ranked:
            if RERANK_REQUIRED:
                return _text({"error": "重排服务不可用或无有效结果"})
            # 没部署重排服务：保留引擎原始顺序，不套 min_score（没有分数可比）
            logger.warning("重排服务不可用(%s)，本次降级为引擎原始顺序", RERANK_URL)
            ranked = [{
                "title": d.get("title", ""),
                "url": d.get("url", ""),
                "content": d["text"],
                "published_date": d.get("published_date", ""),
            } for d in documents]
            for i, r in enumerate(ranked, 1):
                r["rank"] = i
            no_rerank = True

    # 净化：内容级去重 + 站点约束（按分数降序保留，0.95 相似度视为转载）
    ranked = await dedup_content_and_site(ranked)

    if no_rerank:
        # 没有重排分数，用引擎原始顺序 + 站点约束截断，不套 min_score
        kept = ranked[:top_k]
        if not kept:
            return _text({"error": "搜索工具无该结果"})
        results = kept
    else:
        # 只有相关性 > min_score 的结果才显示
        kept = [r for r in ranked if r["score"] > min_score][:top_k]
        if not kept:
            return _text({"error": "搜索工具无该结果", "min_score": min_score})
        # 质量源保底：被滤掉的高分质量源补入（最多 2 条，置于尾部，标注 source_boost）
        results = quality_boost(ranked, kept)

    if not synthesize:
        # 关掉 LLM 整理：直接回原始列表，跳过正文补全（它只服务于整理）
        return _text({
            "query": query,
            "returned": len(results),
            "results": results,
            "cached": cache_hit,
            "llm": "off",
        })

    # 正文补全（只影响 content 字段，供 LLM 整理引用更充分的原文）
    await enhance_contents(results)

    # 第④级: LLM 整理（重排结果 → DeepSeek 去噪精简；命中缓存直接返回；
    # 失败降级为 JSON 列表）
    summary, llm_error = await llm_synthesize(query, results, cache_key=cache_key)
    if summary:
        return [types.TextContent(type="text", text=summary)]

    # LLM 层失败时才回退原始列表, 并显式回传失败原因
    # （原先静默降级, 长文本时看起来就像"没有 LLM 优化"）
    return _text({
        "query": query,
        "returned": len(results),
        "results": results,
        "cached": cache_hit,
        "llm": "degraded",
        "llm_error": llm_error,
    })


# ── MCP 注册 ──────────────────────────────────────────────────────


@server.list_tools()
async def handle_list_tools() -> list[types.Tool]:
    return [
        types.Tool(
            name="smart_search",
            description="统一搜索工具（原 smart_search / deep_search / rag_search 合并）。"
                        "多引擎并发检索（Tavily 必选，Exa / 知乎 / Brave 配置后自动加入），"
                        "四引擎均有本地配额（Tavily 1000 credits/月且 advanced 每次 2 credits、"
                        "Exa $10/月、知乎 5000 次/天、Brave 1000 次/月），"
                        "用尽后各自自动跳过、不会报错也不会超支；"
                        "可选 BGE cross-encoder 相关性重排（未部署则保持引擎原始顺序），"
                        "只显示相关性大于 min_score（默认 0.3）的结果；"
                        "结果经内容级去重、站点约束与质量源保底净化；"
                        "topic=news（或 topic=auto 且 days>0）走新闻检索，结果带发布时间、"
                        "由 LLM 按当前时间核对时效；"
                        "默认由 LLM 去噪整理为「整理/推荐关键词/来源」固定格式，"
                        "LLM 不可用时降级为原始结果列表。"
                        "synthesize=false 可跳过 LLM 整理，直接返回原始结果列表（更快、不消耗模型额度）。"
                        "如果没有任何相关结果，会明确回传“搜索工具无该结果”。"
                        "查询为英文时自动走「英文直搜」：Tavily+Exa+Brave 并发、跳过 BGE 重排、"
                        "按引擎原始相关性排序取 top_k，min_score 在该模式下不生效。",
            inputSchema={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "搜索关键词/问题"
                    },
                    "max_results": {
                        "type": "integer",
                        "description": "搜索候选结果数（默认 5，上限 20）",
                        "default": 5
                    },
                    "top_k": {
                        "type": "integer",
                        "description": "精排后保留的最相关结果数（默认 3，token 优化）",
                        "default": 3
                    },
                    "days": {
                        "type": "integer",
                        "description": "限定近N天的结果（0=不限）。只在 news 模式生效（topic=news，或 topic=auto 且 days>0）；Tavily 在 general 模式会忽略该参数",
                        "default": 0
                    },
                    "topic": {
                        "type": "string",
                        "enum": ["auto", "general", "news"],
                        "description": "检索模式。auto（默认）= 有 days 时走 news，否则 general；news 用于时事与最新动态（带发布时间、支持 days 过滤），general 用于深度文章与非新闻内容",
                        "default": "auto"
                    },
                    "min_score": {
                        "type": "number",
                        "description": "相关性门槛，只保留相关性大于此值的结果（默认 0.3，BGE rerank 分数为 logits 尺度，0.3 以上为强相关）",
                        "default": 0.3
                    },
                    "synthesize": {
                        "type": "boolean",
                        "default": True,
                        "description": "是否用 LLM 把结果去噪整理成「整理/推荐关键词/来源」格式（默认 true）。"
                                       "关掉则直接返回原始 JSON 结果列表，跳过 LLM 调用与正文补全，更快、不消耗模型额度"
                    }
                },
                "required": ["query"]
            }
        ),
    ]


@server.call_tool()
async def handle_call_tool(name: str, arguments: dict) -> list[types.TextContent]:
    try:
        if name != "smart_search":
            raise ValueError(f"Unknown tool: {name}")
        return await _smart_search(arguments or {})
    except requests.RequestException as e:
        return _text({"error": f"网络请求失败: {str(e)}"})
    except json.JSONDecodeError as e:
        return _text({"error": f"响应解析失败: {str(e)}"})
    except (KeyError, ValueError, IndexError) as e:
        return _text({"error": f"参数错误: {str(e)}"})
    except Exception as e:
        return _text({"error": f"未知错误: {type(e).__name__}: {str(e)}"})


async def main():
    async with mcp.server.stdio.stdio_server() as (read_stream, write_stream):
        await server.run(
            read_stream,
            write_stream,
            server.create_initialization_options(),
        )


if __name__ == "__main__":
    asyncio.run(main())
