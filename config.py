# -*- coding: utf-8 -*-
"""全局配置：路径、数据源、统计窗口等。"""
import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
OUTPUT_DIR = os.path.join(BASE_DIR, "output")
DB_PATH = os.path.join(DATA_DIR, "etf_shares.db")
REPORT_PATH = os.path.join(OUTPUT_DIR, "etf_index_share_report.html")

for _d in (DATA_DIR, OUTPUT_DIR):
    os.makedirs(_d, exist_ok=True)

HTTP_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"),
    "Referer": "https://fundf10.eastmoney.com/",
}
QUOTE_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
    "Referer": "https://gu.qq.com/",
}
# 交易所官方接口请求头（份额数据权威来源）
SSE_HEADERS = {
    "User-Agent": HTTP_HEADERS["User-Agent"],
    "Referer": "https://www.sse.com.cn/",
}
SZSE_SCALE_HEADERS = {
    "User-Agent": HTTP_HEADERS["User-Agent"],
    "Referer": "https://www.szse.cn/market/fund/volume/etf/index.html",
}
SZSE_LIST_HEADERS = {
    "User-Agent": HTTP_HEADERS["User-Agent"],
    "Referer": "https://www.szse.cn/market/fund/etf/index.html",
}
# 东方财富基金详情接口（直接返回跟踪指数代码 INDEXCODE，权威）
FUND_INDEX_HEADERS = {
    "User-Agent": HTTP_HEADERS["User-Agent"],
    "Referer": "https://fund.eastmoney.com/",
}

# 深交所日频规模接口一次最多查询 6 个月，留出余量
SZSE_HISTORY_DAYS = 180
# 上交所日频接口按单日查询，为目标日期向前回溯的最大天数（用于跳过周末/休市日）
SSE_PROBE_BACK_DAYS = 12

TIMEOUT = 12          # 单请求超时（秒）
RETRIES = 2           # 单请求重试次数
F10_WORKERS = 6       # F10 并发抓取线程数
QUOTE_BATCH = 50      # 腾讯行情单批请求的证券数量
META_REFRESH_DAYS = 30   # 基金概况（跟踪指数）缓存有效期
GMBD_REFRESH_DAYS = 7    # F10 规模变动（历史份额）补全频率
INDEX_DICT_REFRESH_DAYS = 30  # 官方指数字典（中证/国证官网全量清单）缓存天数
INDEX_RESOLVE_WORKERS = 8     # 跟踪指数解析（基金详情接口）并发数
FUND_INDEX_MIN_INTERVAL = 0.4  # 基金详情接口最小请求间隔（秒）——该接口限流较严
FUND_INDEX_RETRIES = 4         # 基金详情接口遇「网络繁忙」时的重试次数
# 主动 ETF 没有跟踪指数：给它们一个固定的合成维度，避免反复调用已被阻断的
# 基金详情接口，也避免报告里出现「未识别跟踪指数」。
ACTIVE_ETF_KEYWORDS = ("主动",)
NO_INDEX_CODE = "ACTIVE"
NO_INDEX_NAME = "主动ETF（无跟踪指数）"

# ---- 真人节奏浏览器抓取（可选，默认开启；无 Chrome/CDP 时自动回退 urllib）----
# 背景：服务端会识别纯 urllib 脚本请求并阻断（东财 FundMNBasicInformation 返回
# ErrCode=61136403「网络繁忙」）。开启后所有外部请求优先在**可见 Chrome**中完成：
# 先访问官网落地页、停留/滚动/移动鼠标，再带真实 referer 取数，按域名随机限速。
USE_HUMAN_BROWSER = os.environ.get("ETF_NO_BROWSER", "").lower() not in ("1", "true", "yes")
HUMAN_BROWSER_CDP = "http://127.0.0.1:9222"
# 固定复用同一个 Chrome 用户目录（目录联接指向默认 profile），禁止新建空白 profile
# 注意：真正的目录联接在 simuwang-fetcher 项目目录下（不是 skill 目录），
# 指向 C:/Users/14728/AppData/Local/Google/Chrome/User Data
HUMAN_BROWSER_CHROME_JUNCTION = (
    "C:/Users/14728/WorkBuddy/开发/simuwang-fetcher/.session/chrome-junction"
)
HUMAN_BROWSER_CHROME_EXE = ""  # 留空则自动探测 chrome.exe
HUMAN_BROWSER_AUTOSTART = True  # CDP 离线时拉起可见 Chrome（绝不使用 headless）
HUMAN_BROWSER_FETCH_GAP = (0.30, 0.90)   # 同域名两次请求之间的随机间隔（秒）
HUMAN_BROWSER_DWELL = (0.8, 2.0)         # 打开落地页后的停留时间（秒）
HUMAN_BROWSER_RETRIES = 1                # 被阻断后的额外重试次数
# 必须带真实 referer、且不允许跨域 fetch 的站点：让 Chrome 从官网页面导航过去
HUMAN_BROWSER_NAV_HOSTS = {
    "query.sse.com.cn",        # commonQuery 必须带真实 referer，禁止跨域 fetch
    "fundmobapi.eastmoney.com",  # 基金详情接口同样拒绝跨域
    "qt.gtimg.cn",             # 腾讯行情非标准 CORS，导航读取正文
    "searchadapter.eastmoney.com",  # 东财搜索适配接口无 CORS 头
}
# 各站点的"真人入口页"：首次访问时先打开它，再在页面上下文里取数
HUMAN_BROWSER_LANDING = {
    "query.sse.com.cn": "https://www.sse.com.cn/assortment/fund/etf/list/scale/",
    "www.szse.cn": "https://www.szse.cn/market/fund/etf/index.html",
    "fund.eastmoney.com": "https://fund.eastmoney.com/",
    "fundf10.eastmoney.com": "https://fundf10.eastmoney.com/",
    "fundmobapi.eastmoney.com": "https://fund.eastmoney.com/",
    "searchadapter.eastmoney.com": "https://www.eastmoney.com/",
    "qt.gtimg.cn": "https://gu.qq.com/",
    "www.csindex.com.cn": "https://www.csindex.com.cn/",
    "www.cnindex.com.cn": "https://www.cnindex.com.cn/",
}

# 交易所 ETF 份额日报通常在该时点之后才发布（A股 15:00 收盘，份额日报多在晚间更新）。
# 用于判断「早间已抓取过」的情况是否需要收盘后再补抓一次。
DATA_READY_HOUR = 18

# 变化窗口（天）-> 允许使用的最近历史记录距目标日期的最大偏差（天）
# 历史份额来源有两类：
#   quote : 每次运行写入的行情快照（日频，随运行逐步积累）
#   gmbd  : 官网 F10「规模变动」披露的季度末总份额（官方最细粒度历史数据）
WINDOWS = [
    ("1d", "最近1日", 1, 4),
    ("1w", "最近1周", 7, 6),
    ("1m", "最近1月", 30, 20),
    ("3m", "最近3月", 91, 45),
    ("6m", "最近6月", 182, 60),
]
