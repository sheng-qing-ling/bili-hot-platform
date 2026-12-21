# bili-hot-platform

**B站综合热门数据分析中台**课程大作业。项目按“采集层 → 存储层 → 加工层 → 后端服务层 → 前端展示层”组织，采集 B 站综合热门公开数据，写入 SQLite，使用 Pandas 加工派生指标，由 FastAPI 提供分析接口，最终用 Streamlit 展示看板。

学号：2430511116

姓名：李达盛

## 一、项目目录

```text
bili-hot-platform/
├── db.py                       # 存储层：SQLite 连接、建表、索引
├── collector.py                # 采集层：Scrapling Fetcher、重试、降级、落盘
├── processor.py                # 加工层：Pandas 派生列并 UPDATE 回表
├── api.py                      # 后端服务层：FastAPI 分析与明细接口
├── dashboard.py                # 前端展示层：Streamlit + requests + Altair
├── run.py                      # 一键启动：每次采集加工并管理两个服务
├── requirements.txt            # 运行依赖
├── README.md                   # 使用说明
├── .gitignore
├── tests/
│   ├── test_platform.py        # 采集、加工、API 回归测试
│   └── test_run.py             # run.py 数据处理、参数和进程清理测试
└── data/
    ├── raw.json                # 原始接口响应（运行采集后生成）
    └── bilibili.db             # SQLite 数据库（运行后生成）
```

## 二、分层设计

| 层次       | 文件           | 职责                                                                                                                                                                                               |
| ---------- | -------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 采集层     | `collector.py` | 通过 Scrapling 的 HTTP `Fetcher` 请求公开接口；识别 `v_voucher` 软风控并退避重试；重试耗尽后启用一次排行榜降级源；展平嵌套字段；保存 `raw.json`；按本地采集日清理旧数据并 `INSERT OR REPLACE` 写库 |
| 存储层     | `db.py`        | 统一 `data/bilibili.db` 路径，提供 `get_connection()`、`init_db()` 和查询索引                                                                                                                      |
| 加工层     | `processor.py` | 用 Pandas 计算点赞率、投币率、收藏率、弹幕密度、时长分箱和标题文本特征；只 `UPDATE` 派生列                                                                                                         |
| 后端服务层 | `api.py`       | FastAPI 分析接口、Pydantic 响应模型、排序字段白名单、`/docs` 文档                                                                                                                                  |
| 前端展示层 | `dashboard.py` | 只用 `requests` 调用 FastAPI，展示指标卡、筛选器、Altair 图表和 `st.dataframe` 明细，不导入 `sqlite3` 或 `db`                                                                                      |

## 三、快速开始

### 1. 环境要求

- Python 3.10 及以上
- 可访问 `api.bilibili.com` 的网络环境
- 不需要下载浏览器或执行 `playwright install`；采集只调用 Scrapling 的 HTTP `Fetcher`，项目代码不导入 Selenium、Playwright 或 Patchright

### 2. 安装依赖

Windows PowerShell：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

macOS / Linux：

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

### 3. 一键启动（推荐）

安装依赖后，在项目根目录执行：

```powershell
.\.venv\Scripts\python.exe run.py
```

如果已经激活虚拟环境，直接运行 `python run.py` 即可。脚本只使用 Python 标准库，会自动完成三件事：

1. **每次启动都刷新数据**：无论数据库是否已有数据，都会运行 `collector.py` 采集，再运行幂等的 `processor.py` 加工派生列。采集失败但库中已有数据时，会记录警告并使用现有数据继续启动，且不清理旧数据；库为空且采集失败时才会中断启动。
2. **依次启动服务**：先用当前 Python 环境启动 FastAPI，轮询 `/api/summary` 确认就绪，再启动 Streamlit 并等待健康检查通过，避免看板比后端先启动而报错。
3. **统一管理进程**：启动成功后自动打开浏览器；按 `Ctrl+C` 会停止 FastAPI 和 Streamlit。任一服务意外退出时，脚本会停止另一个服务并返回非零退出码。

常用参数：

| 命令                                                  | 作用                                                     |
| ----------------------------------------------------- | -------------------------------------------------------- |
| `python run.py`                                       | 先采集并加工，再启动 FastAPI（8000）和 Streamlit（8501） |
| `python run.py --prepare-only`                        | 只执行采集和加工，不启动服务                             |
| `python run.py --refresh`                             | 兼容旧命令；默认已每次采集，行为与不带该参数相同         |
| `python run.py --refresh --prepare-only`              | 兼容旧命令，仍执行采集和加工后退出                       |
| `python run.py --date 2026-12-22 --prepare-only`      | 以指定日期标记采集并加工，用于模拟跨天测试               |
| `python run.py --no-browser`                          | 启动服务但不自动打开浏览器                               |
| `python run.py --api-port 8001 --dashboard-port 8502` | 使用自定义端口启动                                       |
| `python run.py --host 0.0.0.0 --no-browser`           | 允许局域网访问（按需使用）                               |

默认访问地址为看板 <http://127.0.0.1:8501>、接口文档 <http://127.0.0.1:8000/docs>。若端口已被占用，`run.py` 会在启动前给出占用提示和换端口示例，不会强行结束已有进程。`run.py` 会把看板的 `BILI_API_BASE` 自动指向它启动的 API 地址，无需手工设置环境变量。

### 4. 分步手动启动（备选）

需要打开四个终端，并都位于项目根目录。Windows 下可将下文的 `python` 换成 `.\.venv\Scripts\python.exe`，或先执行 `.\.venv\Scripts\Activate.ps1`。

```bash
# 终端 1：采集综合热门第 1-3 页，保存 raw.json 并写入 SQLite
python collector.py

# 终端 2：Pandas 计算派生列并写回 videos 表
python processor.py

# 终端 3：启动 FastAPI（默认端口 8000）
python api.py

# 终端 4：启动 Streamlit（默认端口 8501）
python -m streamlit run dashboard.py --server.port 8501
```

启动完成后访问：

- 看板：<http://localhost:8501>
- Swagger 接口文档：<http://localhost:8000/docs>
- 健康入口：<http://localhost:8000/>

`api.py` 也可用 `python -m uvicorn api:app --host 127.0.0.1 --port 8000` 启动。`dashboard.py` 默认请求 `http://localhost:8000`；如后端地址不同，可在启动看板前设置环境变量 `BILI_API_BASE`（PowerShell 示例：`$env:BILI_API_BASE = "http://127.0.0.1:8000"`）。

正常采集时，3 页之间共等待 2 次随机间隔，每次 1.5-3.0 秒。接口异常时会进入重试，最坏情况下等待时间明显变长，这属于低频采集的预期行为。如果最终失败，程序返回非零退出码，已经收到的成功响应仍会写入 `data/raw.json`，便于排查。

## 四、时效性数据更新

### 更新语义

- **时区统一为本地时间**：`collector._utc_now()` 为兼容旧调用保留函数名，实际返回形如 `2026-12-22T08:30:00+08:00` 的本地带时区 ISO 时间；`collector._local_today()` 返回本地日期 `YYYY-MM-DD`，用于 `crawl_date`。
- **每次启动都采集**：`python run.py`、`python run.py --prepare-only` 都会执行 `collector.py` → `processor.py`，不再因为数据库已就绪而跳过。`--refresh` 仅为兼容旧命令保留，不再改变行为。
- **同一天多次启动**：`write_videos()` 只清理非本次采集日的数据，同一天已有行保留。新采集通过 `INSERT OR REPLACE` 按 `bvid` 覆盖，新出现的 `bvid` 直接新增，因此表内是当天多次采集的并集，同一 `bvid` 的字段为最新一次结果。
- **第二天或隔多天启动**：采集返回非空有效记录后，`write_videos()` 在同一个连接、同一个事务内先执行 `DELETE FROM videos WHERE crawl_date < ?` 清理历史日期，再写入本次数据并提交。
- **模拟未来日期的兼容处理**：`--date` 可以传未来日期。若先写入了未来日期的模拟数据，再按本机今天采集，仅删除 `crawl_date < 今天` 会留下未来记录并被接口的 `MAX(crawl_date)` 选中；因此写库时还在同一事务内清理 `crawl_date > 本次采集日` 的模拟记录，确保“先模拟未来、再按今天采集”后表内只剩今天的数据。正常没有未来日期时，此步骤不会删除任何行。
- **空结果保护**：采集成功但有效 `rows` 为空时，`write_videos()` 返回 `(0, 0)`，不执行任何 `DELETE`；`main()` 记录 WARNING，旧数据完整保留。
- **失败保护**：采集失败时 `collector.py` 仍保存已经收到的响应到 `raw.json`、返回非零退出码，不调用 `write_videos()`，也不清理数据库。`run.py` 检测到采集失败时，会只读查询 `videos` 表：有现有数据则警告并继续加工、启动；无数据或表不存在才重新抛出 `StartupError`。
- **事务回滚**：`write_videos()` 的清理和写入在同一事务内完成；任一步骤出现 `sqlite3.Error` 时会回滚，不会留下“旧数据已删、新数据没写入”的半清理状态。
- **无损迁移**：`init_db()` 会在旧 `videos` 表缺少 `crawl_date` 时执行 `ALTER TABLE ... ADD COLUMN crawl_date TEXT NOT NULL DEFAULT ''`，不删表、不丢旧行，重复调用幂等。旧数据的 `crawl_date` 为空字符串，仍可被接口读取。
- **只分析最新一天**：`api.py::_load_videos()` 使用 `WHERE crawl_date = (SELECT MAX(crawl_date) FROM videos)`，其余接口自动沿用该过滤；`/api/summary` 新增 `data_date` 字段。若整表 `crawl_date` 都是空字符串，`MAX` 返回 `''`，旧数据仍然可见且 `data_date` 为 `null`。
- **看板日期提示**：指标卡下方显示 `数据日期：YYYY-MM-DD（采集层按本地日期清理旧数据）`；没有有效日期时提示“数据日期：未知（尚未采集或 crawl_date 为空）”。

### 跨天与离线测试场景

以下命令在项目根目录执行；Windows 可用 `.\.venv\Scripts\python.exe` 代替 `python`。

```powershell
# 场景 A：同一天连续准备两次，两次都应运行 collector 与 processor。
python run.py --prepare-only
python run.py --prepare-only
# 预期：两次都有“开始采集数据/采集数据完成”；第二次日志出现
# “清理旧数据 0 条，写入 videos 表 N 条”，bvid 不重复，表内为当天并集。

# 场景 B：模拟指定日期，再用本机今天采集。
python run.py --date 2026-12-22 --prepare-only
python run.py --prepare-only
# 预期：第一条命令把 --date 2026-12-22 传给 collector.py；
# 第二条按本机今天采集，旧日期（包括未来模拟日期）被清理，表内只剩今天。

# 场景 C：断网或接口持续失败时。
python run.py --prepare-only
# 预期：库内已有数据时输出
# “采集失败，将使用现有数据继续启动；看板会显示当前数据日期”，并继续启动；
# 库为空时输出 StartupError 信息并返回非零退出码。

# 场景 D：正常启动后验证日期。
python run.py
# 预期：/api/summary 含 data_date 字段；看板指标卡下方显示数据日期。

# 场景 E：单独运行 collector，确认日志不是元组。
python collector.py --date 2026-12-22
# 预期：日志出现“清理旧数据 x 条，写入 videos 表 y 条（crawl_date=2026-12-22）”。
```

`python collector.py --date` 的非法格式（如 `2026/12/22`、`2026-1-1`）会在请求网络前报错并返回退出码 `2`。

## 五、采集层说明

### 数据源与节奏

- 主数据源：`GET https://api.bilibili.com/x/web-interface/popular?ps=50&pn=1..3`
- 降级数据源：`GET https://api.bilibili.com/x/web-interface/ranking/v2?rid=0&type=all`
- 只请求公开 JSON 接口，不登录、不携带 Cookie、不绕过验证码、不调用浏览器自动化。
- `fetch_json(url, params)` 封装 `scrapling.fetchers.Fetcher.get(...).json()`。该函数也显式传入 `retries=1`，关闭 Scrapling 的库内重试，所有重试统一由项目控制，防止请求次数被放大。若未来 Scrapling 调整 `Fetcher` 或 `Response.json()` 接口，只需替换这个适配函数。
- `requirements.txt` 使用 Scrapling 官方的 `scrapling[fetchers]` 附件，因为 0.5.x 的 HTTP `Fetcher` 在导入链上还依赖该附件中的 `curl_cffi`、`browserforge`、`patchright` 等包。这里只调用 `Fetcher.get()` 的 HTTP 引擎，不会调用浏览器 Fetcher，也不会启动浏览器或下载浏览器驱动。
- 相邻两次独立请求之间使用 `random.uniform(1.5, 3.0)` 秒的等待，包括继续采集下一页以及切换到降级源之前。

### 重试与降级

- `attempt=0` 是首次请求；失败后共允许 **8 次重试**，即最多 9 次 HTTP 请求。
- 第 1 到第 8 次重试前的等待时间由公式 `2 + attempt * 1.5` 计算，其中 `attempt` 依次为 `0..7`，即：2.0、3.5、5.0、6.5、8.0、9.5、11.0、12.5 秒。
- 网络异常、JSON 解析失败、接口 `code != 0`、响应缺少 `data.list`、`data` 中出现 `v_voucher` 都会触发同一套重试。
- 如果主数据源当前页重试耗尽，整个采集过程只会启用一次 `ranking` 降级源；降级成功后用排行榜的 100 条记录继续本次采集并结束翻页，不再请求后续热门页。若降级源也失败则抛出 `CollectionError`。
- 降级源与已获取的热门记录按 `bvid` 使用 `INSERT OR REPLACE` 入库，同一个 `bvid` 以最后写入者为准，`source` 记录为 `popular` 或 `ranking`。

### 原始响应 `data/raw.json`

```json
{
  "crawl_time": "2026-12-22T08:00:00+08:00",
  "crawl_date": "2026-12-22",
  "primary_url": "https://api.bilibili.com/x/web-interface/popular",
  "fallback_url": "https://api.bilibili.com/x/web-interface/ranking/v2",
  "fallback_used": false,
  "fallback_reason": null,
  "responses": [
    {
      "source": "popular",
      "page": 1,
      "url": "https://api.bilibili.com/x/web-interface/popular",
      "params": {"ps": 50, "pn": 1},
      "received_at": "2026-12-22T08:00:01+08:00",
      "response": {"code": 0, "message": "OK", "data": {"list": []}}
    }
  ]
}
```

上例只用于说明结构，`response` 中保存的是接口返回的完整原始对象；文件通过临时文件原子替换写入，编码为 UTF-8。

### 字段展平

`owner`、`stat`、`dimension` 和 `rcmd_reason` 都显式取值，不把嵌套 dict 直接写入 SQLite：

- `partition` 取 `tname`，`partition_v2` 取 `tnamev2`，`partition_top` 取 `pid_name_v2`。
- `now_rank`、`his_rank` 优先取顶层同名字段，缺失时从 `stat.now_rank`、`stat.his_rank` 提取，兼容当前热门接口的实际结构。
- `pubdate_ts` 保留原始 Unix 秒；`pubdate` 用 UTC 时区转为 ISO 8601 字符串，例如 `2023-11-14T22:13:20+00:00`。
- `extract_rcmd_reason(item)` 返回 `(text, reason_type)`：`dict` 取 `content`（缺省空串）和 `reason_type`（缺省 0）；`str` 原样返回文本且类型为 0；`None` 返回 `("", 0)`。
- 计数类字段缺失按 0；`dimension_width`、`dimension_height`、`pubdate_ts`、`pubdate` 等缺失保留 `None`（SQLite 中为 `NULL`）；`title` 是 `NOT NULL`，缺失时写空字符串。
- 缺少有效 `bvid` 的记录会被计数并跳过，其余记录继续处理。
- `crawl_time` 在每次采集开始时生成一次，使用带本地时区的 ISO 时间字符串；`crawl_date` 使用本地日期 `YYYY-MM-DD`，并原样透传给每条展平记录和 `raw.json`。

## 六、存储与 Pandas 加工

### SQLite

- 数据库文件：`data/bilibili.db`，表名 `videos`，`bvid` 为主键。
- 原始采集字段共 34 个（含 `crawl_date`），派生字段 9 个，合计 43 列；新建表中 `crawl_date` 紧跟 `crawl_time`，定义为 `TEXT NOT NULL DEFAULT ''`，并为其创建 `idx_videos_crawl_date` 索引。旧表通过 `ALTER TABLE ADD COLUMN` 迁移时，SQLite 会把新列追加到物理列末尾；所有查询按列名访问，不影响字段含义和数据。
- 采集层按 `crawl_date` 保留当天数据并用 `INSERT OR REPLACE` 写入原始字段。同一 `bvid` 重复采集时原始字段会更新，派生列会变回 `NULL`；`run.py` 每次采集后都会自动运行 `processor.py` 补回派生列，因此完整刷新流程始终是 `collector.py` → `processor.py`。
- 数据库采用 SQLite 默认文件模式，不依赖额外数据库服务；每次 FastAPI 请求建立独立连接，避免跨请求缓存不一致。

### 派生列

| 列                | 计算规则                                                                                                  |
| ----------------- | --------------------------------------------------------------------------------------------------------- |
| `like_rate`       | `likes / views`，`views = 0` 时为 `NULL`                                                                  |
| `coin_rate`       | `coins / views`，`views = 0` 时为 `NULL`                                                                  |
| `fav_rate`        | `favorites / views`，`views = 0` 时为 `NULL`                                                              |
| `danmaku_density` | `danmaku / duration_sec`，`duration_sec = 0` 时为 `NULL`                                                  |
| `duration_bin`    | 左闭右开：`[0,180)` → `<3min`；`[180,600)` → `3-10min`；`[600,1800)` → `10-30min`；`[1800,+∞)` → `>30min` |
| `title_len`       | 标题字符串长度（包含标题中的标点和空格）                                                                  |
| `has_question`    | 标题是否包含 `?` 或 `？`，是 1 否 0                                                                       |
| `has_number`      | 标题是否包含数字字符，是 1 否 0                                                                           |
| `has_pronoun`     | 标题是否包含“你”“我”“他”之一，是 1 否 0                                                                   |

`processor.py` 使用参数化 `UPDATE videos SET ... WHERE bvid = ?` 仅更新派生列，保留全部原始字段。加工前调用 `init_db()`，因此对尚未建库的空环境也可安全运行并返回 0。

## 七、FastAPI 接口

基础地址：`http://localhost:8000`。所有接口每次请求都新读 SQLite，并通过 `_load_videos()` 只读取 `crawl_date = MAX(crawl_date)` 的最新一天数据；无数据时列表接口返回 `[]`，`/api/summary` 返回计数 0、均值 `null`、`data_date: null`。

| 方法与路径                    | 查询参数                                                                                             | 说明与返回字段                                                                                                                                                                          |
| ----------------------------- | ---------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `GET /api/summary`            | 无                                                                                                   | `total_videos`、`avg_views`、`avg_like_rate`、`avg_coin_rate`、`up_count`、`data_date`；均值忽略空值，UP 主数按有效 `up_mid` 去重，`data_date` 取最新非空 `crawl_date`，全空时为 `null` |
| `GET /api/by-partition`       | `partition` 可选、`min_views` 默认 0                                                                 | 返回 `partition`、`video_count`、`avg_views`、`avg_like_rate`、`avg_duration_sec` 列表；默认按平均播放降序                                                                              |
| `GET /api/up-ranking`         | `limit` 默认 10，范围 1-100                                                                          | 返回 `up_name`、`up_mid`、`video_count`（上榜次数）、`avg_views`；按上榜次数、平均播放降序                                                                                              |
| `GET /api/videos`             | `partition`、`min_views`、`sort_by` 默认 `views`、`sort_order` 默认 `desc`、`limit` 默认 50（1-500） | 返回最新一天 `videos` 表全部 43 列的明细列表；先筛选，再按白名单字段稳定排序，最后截取 `limit`                                                                                          |
| `GET /api/duration-partition` | `partition`、`min_views`                                                                             | 返回完整的时长分箱 × 分区网格：`duration_bin`、`partition`、`video_count`、`avg_views`、`avg_like_rate`；无视频的格子计数为 0                                                           |
| `GET /api/rcmd-comparison`    | 无                                                                                                   | 扩展分析：按 `rcmd_reason_type = 3` 筛选“高点赞标注”组，与“其他视频”比较视频数、平均播放、平均点赞率、平均投币率、平均收藏率                                                            |

### 分区口径

所有分区统计使用同一个展示口径：

1. 优先使用 `partition_top`（`pid_name_v2`，一级大类）；
2. 若 `partition_top` 缺失或为空，退回 `partition_v2`（`tnamev2`）；
3. 仍为空则归为 `未知分区`。

`partition` 查询参数是对这个分析分区做精确匹配，因此可以直接传入 `/api/by-partition` 返回的 `partition` 值。没有使用粒度过细的 `partition`（`tname`）做分组。

### `sort_by` 白名单

只允许以下 14 个值，其他输入返回 HTTP 400，参数值不会拼接进 SQL：

```text
views, likes, coins, favorites, danmaku, shares, replies,
like_rate, coin_rate, fav_rate, danmaku_density,
duration_sec, pubdate_ts, title_len
```

`limit` 越界（如 0、501）由 FastAPI 校验并返回 HTTP 422。SQL 始终是固定的 `SELECT * FROM videos WHERE crawl_date = (SELECT MAX(crawl_date) FROM videos)`，筛选、分组、排序由 Pandas 在内存中完成，数据规模小，逻辑清晰。

### 调用示例

```bash
curl "http://localhost:8000/api/summary"
curl "http://localhost:8000/api/by-partition?partition=知识&min_views=10000"
curl "http://localhost:8000/api/up-ranking?limit=10"
curl "http://localhost:8000/api/videos?partition=知识&min_views=10000&sort_by=like_rate&sort_order=desc&limit=20"
curl "http://localhost:8000/api/duration-partition?min_views=10000"
curl "http://localhost:8000/api/rcmd-comparison"
```

`/api/by-partition` 返回示例：

```json
[
  {
    "partition": "知识",
    "video_count": 12,
    "avg_views": 352014.25,
    "avg_like_rate": 0.081234,
    "avg_duration_sec": 486.5
  }
]
```

## 八、Streamlit 看板

`dashboard.py` 不导入 `sqlite3`、`db` 或 `collector`，不直接打开数据库，也不在前端写 `groupby` 统计分析；所有统计数字来自 FastAPI：

| 页面区域    | 使用的接口                | 展示内容                                                                                                      |
| ----------- | ------------------------- | ------------------------------------------------------------------------------------------------------------- |
| 顶部指标卡  | `/api/summary`            | 视频总数、平均播放、平均点赞率、平均投币率、上榜 UP 主数；指标卡下方展示 `data_date` 数据日期或未知提示       |
| 侧边栏      | `/api/by-partition`       | 分区下拉选项；另有播放量下限、排序字段、排序方向                                                              |
| 分区表现    | `/api/by-partition`       | 各分区平均播放量横向柱状图、各分区平均点赞率对比图                                                            |
| 时长 × 分区 | `/api/duration-partition` | Altair 热力图，单元格显示视频数，悬停显示平均播放和点赞率                                                     |
| UP 主排行   | `/api/up-ranking`         | 上榜次数 Top10 横向柱状图                                                                                     |
| 延伸分析    | `/api/rcmd-comparison`    | 折叠面板中的“高点赞标注 vs 其他视频”互动率对比表                                                              |
| 视频明细    | `/api/videos`             | 经筛选、排序的视频列表：标题、UP 主、分区、播放量、点赞率、投币率、收藏率、时长、时长分箱、推荐理由、B 站链接 |

排序字段下拉映射为：播放量 `views`、点赞率 `like_rate`、投币率 `coin_rate`、收藏率 `fav_rate`、弹幕密度 `danmaku_density`、点赞数 `likes`、投币数 `coins`、收藏数 `favorites`、发布时间 `pubdate_ts`。

请求封装在 `api_get()` 中，捕获连接失败、超时、HTTP 错误和 JSON 解析错误，并通过 `st.error` / `st.info` 给用户可见提示，不会因为后端未启动而白屏。

## 九、测试

已经补充 `tests/test_platform.py` 和 `tests/test_run.py`，覆盖：

- `rcmd_reason` 的 dict、str、None、缺省情况；
- 嵌套字段展平、顶层与 `stat` 中排名字段的兼容、缺失字段；
- 8 次重试、退避序列和 `v_voucher` 软风控；
- 三页正常采集、主数据源重试耗尽后只降级一次；
- 时长分箱左闭右开边界、标题特征、零分母为空；
- Pandas 加工后原始字段不丢失、重复加工幂等、空库安全；
- API 标题、汇总、筛选、UP 排行、时长交叉网格、`rcmd_reason_type=3` 对比；
- `sort_by` 白名单拦截注入字符串、`limit` 校验、无数据返回空列表；
- `INSERT OR REPLACE` 的 `bvid` 唯一性、`crawl_date` 字段位置、43 列表结构和日期索引；
- 旧表 42 列结构到 43 列的幂等迁移，旧行和 `crawl_date=''` 默认值完整保留；
- 同一天两次写入的并集与最新覆盖、次日清理旧日期、未来模拟日期清理；
- `rows=[]` 不清理旧数据、写入约束错误时 DELETE 与 INSERT 一起回滚；
- `collector.py --date` 的透传、非法日期返回 2、空结果 WARNING、日志中的清理/写入条数；
- API 只读取最新 `crawl_date`、`/api/summary.data_date`、旧库空 `crawl_date` 仍可见；
- `run.py` 的数据库状态判断（缺库、空库、待加工、已就绪、损坏库）；
- 每次启动都采集和加工、`--date` 透传、`--refresh` 兼容行为、加工后兜底校验；
- 采集失败且有旧数据时继续、无旧数据或表不存在时抛出 `StartupError`；
- 自定义端口、端口占用检测、帮助参数、等待服务就绪和子进程清理。

```bash
python -m pytest -q
```

测试数据只写入 pytest 临时目录，不会向 `data/bilibili.db` 写入测试记录；采集测试通过 monkeypatch 替换网络函数和 `sleep`，不会真实访问 B 站或等待退避时间。

## 十、常见问题

- **采集失败**：先查看控制台日志和 `data/raw.json` 中的 `fallback_used`、`fallback_reason`、`responses`。可能是网络不可达、接口临时异常或公开接口所在地区不可用；项目不会登录或绕过验证码。单独运行 `collector.py` 会返回非零且不清理数据库；通过 `run.py` 启动时，如果已有旧数据会提示“采集失败，将使用现有数据继续启动；看板会显示当前数据日期”。
- **看板提示无法访问接口**：确认终端 3 的 FastAPI 正在监听 8000 端口，浏览器可打开 <http://localhost:8000/docs>，再点击 Streamlit 右上角的 Rerun。
- **刚重新运行采集，图表指标为空**：`INSERT OR REPLACE` 会重置被覆盖行的派生列，接着再运行一次 `python processor.py` 即可，无需重启 FastAPI，因为每个请求都会重新读数据库。
- **同一天重复运行采集后总数超过 150**：这是“当天并集”语义，属于正常现象。同一天内旧记录不删除，`bvid` 仍唯一且同 `bvid` 为最新一次覆盖；到第二天或更晚日期采集成功后，`crawl_date` 早于当天的记录会在写库事务中清理。
- **端口被占用**：优先使用 `python run.py --api-port 8001 --dashboard-port 8502` 同时换端口启动；也可手动运行 `python -m uvicorn api:app --port 8001`，并设置 `BILI_API_BASE=http://localhost:8001` 后再启动 Streamlit。
