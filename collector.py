"""采集层：使用 Scrapling 的 HTTP Fetcher 低频采集 B 站公开热门数据。"""

from __future__ import annotations

import argparse
import json
import logging
import random
import sqlite3
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from db import DB_PATH, RAW_PATH, get_connection, init_db

LOGGER = logging.getLogger(__name__)

PRIMARY_URL = "https://api.bilibili.com/x/web-interface/popular"
FALLBACK_URL = "https://api.bilibili.com/x/web-interface/ranking/v2"

PAGE_SIZE = 50
MAX_PAGES = 3
MAX_RETRIES = 8
MIN_INTERVAL_SECONDS = 1.5
MAX_INTERVAL_SECONDS = 3.0
FETCH_TIMEOUT_SECONDS = 20.0

VIDEO_COLUMNS: tuple[str, ...] = (
    "bvid",
    "aid",
    "title",
    "desc",
    "pic",
    "cid",
    "up_name",
    "up_mid",
    "partition",
    "partition_v2",
    "partition_top",
    "tid",
    "duration_sec",
    "views",
    "likes",
    "coins",
    "favorites",
    "danmaku",
    "shares",
    "replies",
    "dislike",
    "now_rank",
    "his_rank",
    "pubdate",
    "pubdate_ts",
    "rcmd_reason",
    "rcmd_reason_type",
    "dimension_width",
    "dimension_height",
    "ip_location",
    "copyright",
    "source",
    "crawl_time",
    "crawl_date",
)

INSERT_VIDEO_SQL = (
    f"INSERT OR REPLACE INTO videos ({', '.join(VIDEO_COLUMNS)}) "
    f"VALUES ({', '.join('?' for _ in VIDEO_COLUMNS)})"
)


class CollectionError(RuntimeError):
    """采集或响应结构不符合预期时抛出的业务异常。"""


class FetchError(CollectionError):
    """HTTP 请求或 JSON 解析失败。"""


class SoftRiskError(CollectionError):
    """响应 data 中出现 v_voucher，表示触发软风控。"""


def _utc_now() -> str:
    """返回本地带时区的 ISO 时间字符串（函数名保留以兼容旧调用）。"""

    return datetime.now().astimezone().isoformat(timespec="seconds")


def _local_today() -> str:
    """返回本地日期 YYYY-MM-DD。"""

    return datetime.now().astimezone().date().isoformat()


def _as_int(value: Any, default: int | None = 0) -> int | None:
    """把接口中的数字（也可能是数字字符串）安全转换为 int。"""

    if value is None or value == "":
        return default
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        try:
            return int(float(value))
        except (TypeError, ValueError, OverflowError):
            return default


def _as_text(value: Any) -> str | None:
    """保留 None，其余值转为字符串，避免脏类型导致写库失败。"""

    if value is None:
        return None
    return value if isinstance(value, str) else str(value)


def _as_mapping(value: Any) -> Mapping[str, Any]:
    """接口中的嵌套对象不是 dict 时按空对象处理，保证提取过程不崩溃。"""

    return value if isinstance(value, Mapping) else {}


def _iso_from_timestamp(timestamp: int | None) -> str | None:
    """把 Unix 秒转为 UTC ISO 字符串；非法时间戳返回 None。"""

    if timestamp is None or timestamp <= 0:
        return None
    try:
        return datetime.fromtimestamp(timestamp, tz=timezone.utc).isoformat(
            timespec="seconds"
        )
    except (OverflowError, OSError, ValueError):
        return None


def extract_rcmd_reason(item: Mapping[str, Any]) -> tuple[str, int]:
    """统一展平 rcmd_reason，返回 (推荐理由文本, 推荐理由类型)。

    - dict：content 缺省为空字符串，reason_type 缺省为 0；
    - str：原样作为文本，类型为 0；
    - None 或其他类型：文本为空字符串，类型为 0。
    """

    if not isinstance(item, Mapping):
        return "", 0
    reason = item.get("rcmd_reason")
    if isinstance(reason, Mapping):
        content = reason.get("content")
        text = "" if content is None else str(content)
        reason_type = _as_int(reason.get("reason_type"), 0)
        return text, 0 if reason_type is None else reason_type
    if isinstance(reason, str):
        return reason, 0
    return "", 0


def extract_video(
    item: Any,
    source: str,
    crawl_time: str,
    crawl_date: str,
) -> dict[str, Any] | None:
    """把一条接口数据防御性展平为 videos 表的一行；缺少 bvid 时返回 None。"""

    if not isinstance(item, Mapping):
        return None

    bvid_value = item.get("bvid")
    bvid = "" if bvid_value is None else str(bvid_value).strip()
    if not bvid:
        return None

    owner = _as_mapping(item.get("owner"))
    stat = _as_mapping(item.get("stat"))
    dimension = _as_mapping(item.get("dimension"))

    # 实测热门接口把 now_rank/his_rank 放在 stat 中；同时兼容顶层的字段映射。
    now_rank_value = item.get("now_rank")
    if now_rank_value is None:
        now_rank_value = stat.get("now_rank")
    his_rank_value = item.get("his_rank")
    if his_rank_value is None:
        his_rank_value = stat.get("his_rank")

    pubdate_ts = _as_int(item.get("pubdate"), None)
    pubdate = _iso_from_timestamp(pubdate_ts)
    rcmd_reason, rcmd_reason_type = extract_rcmd_reason(item)

    title = _as_text(item.get("title"))
    return {
        "bvid": bvid,
        "aid": _as_int(item.get("aid"), 0),
        "title": "" if title is None else title,
        "desc": _as_text(item.get("desc")),
        "pic": _as_text(item.get("pic")),
        "cid": _as_int(item.get("cid"), 0),
        "up_name": _as_text(owner.get("name")),
        "up_mid": _as_int(owner.get("mid"), 0),
        "partition": _as_text(item.get("tname")),
        "partition_v2": _as_text(item.get("tnamev2")),
        "partition_top": _as_text(item.get("pid_name_v2")),
        "tid": _as_int(item.get("tid"), 0),
        "duration_sec": _as_int(item.get("duration"), 0),
        "views": _as_int(stat.get("view"), 0),
        "likes": _as_int(stat.get("like"), 0),
        "coins": _as_int(stat.get("coin"), 0),
        "favorites": _as_int(stat.get("favorite"), 0),
        "danmaku": _as_int(stat.get("danmaku"), 0),
        "shares": _as_int(stat.get("share"), 0),
        "replies": _as_int(stat.get("reply"), 0),
        "dislike": _as_int(stat.get("dislike"), 0),
        "now_rank": _as_int(now_rank_value, 0),
        "his_rank": _as_int(his_rank_value, 0),
        "pubdate": pubdate,
        "pubdate_ts": pubdate_ts,
        "rcmd_reason": rcmd_reason,
        "rcmd_reason_type": rcmd_reason_type,
        "dimension_width": _as_int(dimension.get("width"), None),
        "dimension_height": _as_int(dimension.get("height"), None),
        "ip_location": _as_text(item.get("pub_location")),
        "copyright": _as_int(item.get("copyright"), 0),
        "source": source,
        "crawl_time": crawl_time,
        "crawl_date": crawl_date,
    }


def fetch_json(url: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    """Scrapling HTTP Fetcher 适配函数（不使用浏览器自动化）。

    当前按 Scrapling 0.5.x 编写的调用为：
        page = Fetcher.get(url, params=params, ...)
        payload = page.json()

    Scrapling 以后若调整 Fetcher 的方法名、参数或 Response.json 接口，只需替换
    本函数中的导入、Fetcher.get 调用和 page.json()，其余采集流程无需改动。
    retries=1 表示库内部只请求一次；所有重试统一由 _fetch_with_retry 按固定
    退避公式管理，避免库默认重试额外放大请求次数。
    """

    try:
        from scrapling.fetchers import Fetcher

        page = Fetcher.get(
            url,
            params=params or {},
            timeout=FETCH_TIMEOUT_SECONDS,
            retries=1,
            stealthy_headers=True,
            headers={
                "Accept": "application/json, text/plain, */*",
                "Referer": "https://www.bilibili.com/",
            },
        )
        payload = page.json()
    except Exception as exc:  # 第三方库的异常类型随版本变化，在此统一边界收口。
        raise FetchError(f"请求失败：{url}，原因：{exc}") from exc

    if not isinstance(payload, dict):
        raise FetchError(f"响应 JSON 不是对象：{url}")
    return payload


def _parse_items(payload: dict[str, Any]) -> list[Any]:
    """校验业务响应并提取视频列表，同时识别 v_voucher 软风控。"""

    data = payload.get("data")
    if isinstance(data, Mapping) and "v_voucher" in data:
        raise SoftRiskError("响应 data 中出现 v_voucher，触发软风控")

    code = payload.get("code")
    if code != 0:
        raise CollectionError(
            f"接口返回 code={code!r}，message={payload.get('message')!r}"
        )

    if isinstance(data, Mapping):
        items = data.get("list")
    elif isinstance(data, list):
        # 兼容某些降级接口直接以 data 数组返回列表的情况。
        items = data
    else:
        items = None
    if not isinstance(items, list):
        raise CollectionError("接口响应缺少 data.list 列表")
    return items


def _fetch_with_retry(
    source: str,
    page_number: int | None,
    url: str,
    params: dict[str, Any],
    sleep_fn: Callable[[float], None] | None = None,
) -> tuple[dict[str, Any], list[Any]]:
    """请求一页数据；失败共重试 MAX_RETRIES 次，退避 2 + attempt * 1.5 秒。"""

    sleep = sleep_fn or time.sleep
    last_error: CollectionError | None = None
    # attempt=0 是首次请求；失败后等待 2.0 秒进行第 1 次重试，
    # 依此类推，共允许 8 次重试（attempt=8 为最后一次请求，不再等待）。
    for attempt in range(MAX_RETRIES + 1):
        try:
            payload = fetch_json(url, params=params)
            items = _parse_items(payload)
            return payload, items
        except CollectionError as exc:
            last_error = exc
            if attempt >= MAX_RETRIES:
                break
            wait_seconds = 2.0 + attempt * 1.5
            LOGGER.warning(
                "%s（第 %s 页）请求失败：%s；%.1f 秒后进行第 %d/%d 次重试",
                source,
                page_number if page_number is not None else "-",
                exc,
                wait_seconds,
                attempt + 1,
                MAX_RETRIES,
            )
            sleep(wait_seconds)
    raise CollectionError(
        f"{source}（第 {page_number if page_number is not None else '-'} 页）"
        f"重试 {MAX_RETRIES} 次后仍失败：{last_error}"
    ) from last_error


def _polite_pause() -> float:
    """在两次独立接口请求之间随机等待 1.5-3.0 秒。"""

    seconds = random.uniform(MIN_INTERVAL_SECONDS, MAX_INTERVAL_SECONDS)
    LOGGER.info("请求间隔：%.2f 秒", seconds)
    time.sleep(seconds)
    return seconds


def collect_videos(
    raw_document: dict[str, Any] | None = None,
    crawl_date: str | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """采集热门 1-3 页；热门页重试耗尽时仅启用一次排行榜降级源。

    raw_document 由调用方传入时会被原地填充，便于异常退出后仍能保存已收到的
    原始响应。返回 (待入库视频行, 原始响应文档)。
    """

    if crawl_date is None:
        crawl_date = _local_today()
    crawl_time = _utc_now()
    document: dict[str, Any] = raw_document if raw_document is not None else {}
    document.clear()
    document.update(
        {
            "crawl_time": crawl_time,
            "crawl_date": crawl_date,
            "primary_url": PRIMARY_URL,
            "fallback_url": FALLBACK_URL,
            "fallback_used": False,
            "fallback_reason": None,
            "responses": [],
        }
    )

    collected_groups: list[tuple[str, list[Any]]] = []
    fallback_used = False
    successful_requests = 0

    for page_number in range(1, MAX_PAGES + 1):
        if successful_requests > 0:
            _polite_pause()
        params = {"ps": PAGE_SIZE, "pn": page_number}
        try:
            payload, items = _fetch_with_retry(
                "popular", page_number, PRIMARY_URL, params
            )
        except CollectionError as primary_error:
            if fallback_used:
                raise
            fallback_used = True
            document["fallback_used"] = True
            document["fallback_reason"] = str(primary_error)
            LOGGER.error(
                "热门第 %d 页重试耗尽，启用排行榜降级源一次：%s",
                page_number,
                primary_error,
            )
            _polite_pause()
            try:
                ranking_payload, ranking_items = _fetch_with_retry(
                    "ranking", None, FALLBACK_URL, {"rid": 0, "type": "all"}
                )
            except CollectionError as fallback_error:
                raise CollectionError(
                    f"热门接口失败（{primary_error}），排行榜降级源也失败"
                    f"（{fallback_error}）"
                ) from fallback_error
            successful_requests += 1
            document["responses"].append(
                {
                    "source": "ranking",
                    "page": None,
                    "url": FALLBACK_URL,
                    "params": {"rid": 0, "type": "all"},
                    "received_at": _utc_now(),
                    "response": ranking_payload,
                }
            )
            collected_groups.append(("ranking", ranking_items))
            LOGGER.info("降级排行榜采集成功，共 %d 条", len(ranking_items))
            break

        successful_requests += 1
        document["responses"].append(
            {
                "source": "popular",
                "page": page_number,
                "url": PRIMARY_URL,
                "params": params,
                "received_at": _utc_now(),
                "response": payload,
            }
        )
        collected_groups.append(("popular", items))
        LOGGER.info("热门第 %d 页采集成功，共 %d 条", page_number, len(items))

    rows: list[dict[str, Any]] = []
    skipped = 0
    for source, items in collected_groups:
        for item in items:
            row = extract_video(item, source, crawl_time, crawl_date)
            if row is None:
                skipped += 1
                continue
            rows.append(row)

    if skipped:
        LOGGER.warning("有 %d 条数据缺少 bvid 或结构异常，已跳过", skipped)
    LOGGER.info(
        "采集完成：原始记录 %d 条，去重前有效记录 %d 条，降级源使用=%s",
        sum(len(items) for _, items in collected_groups),
        len(rows),
        fallback_used,
    )
    return rows, document


def save_raw(raw_document: Mapping[str, Any], raw_path: Path = RAW_PATH) -> None:
    """原子写入原始响应 JSON，编码为 UTF-8，中文不转义。"""

    path = Path(raw_path).expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = path.with_name(f"{path.name}.tmp")
    serialized = json.dumps(raw_document, ensure_ascii=False, indent=2)
    temporary_path.write_text(serialized + "\n", encoding="utf-8")
    temporary_path.replace(path)
    LOGGER.info("原始响应已保存：%s", path)


def write_videos(
    rows: Sequence[Mapping[str, Any]],
    db_path: Path = DB_PATH,
    crawl_date: str | None = None,
) -> tuple[int, int]:
    """在同一事务内清理非本次采集日的数据并写入，返回 (清理条数, 写入条数)。

    同一 crawl_date 的已有行会保留，因此同一天多次采集会得到并集，同 bvid
    由 INSERT OR REPLACE 以最新一次覆盖。rows 为空时不删任何数据。
    """

    if not rows:
        LOGGER.warning("没有可写入数据库的视频记录，保留现有数据且不执行清理")
        return 0, 0

    if crawl_date is None:
        crawl_date = _local_today()

    init_db(db_path)
    values = [tuple(row.get(column) for column in VIDEO_COLUMNS) for row in rows]
    try:
        with closing(get_connection(db_path)) as connection, connection:
            before_count = connection.execute("SELECT COUNT(*) FROM videos").fetchone()[
                0
            ]
            connection.execute("DELETE FROM videos WHERE crawl_date < ?", (crawl_date,))
            # --date 允许模拟未来日期；这些未来日期的模拟记录同样不属于本次
            # 采集日，若保留会被接口的 MAX(crawl_date) 选中，因此在同一事务清理。
            connection.execute("DELETE FROM videos WHERE crawl_date > ?", (crawl_date,))
            remaining_count = connection.execute(
                "SELECT COUNT(*) FROM videos"
            ).fetchone()[0]
            cleaned = before_count - remaining_count
            connection.executemany(INSERT_VIDEO_SQL, values)
        # 退出 connection 上下文时已提交；发生 sqlite3.Error 时由上下文回滚。
    except sqlite3.Error:
        LOGGER.exception("写入 videos 表失败，事务已回滚，现有数据保持不变")
        raise

    LOGGER.info(
        "清理旧数据 %d 条，写入 videos 表 %d 条（crawl_date=%s）",
        cleaned,
        len(values),
        crawl_date,
    )
    return cleaned, len(values)


def _validated_crawl_date(value: str | None) -> str | None:
    """校验命令行日期参数必须为严格的 YYYY-MM-DD，None 表示使用本地今天。"""

    if value is None:
        return None
    try:
        parsed = datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError as exc:
        raise ValueError("日期必须为 YYYY-MM-DD 格式") from exc
    if parsed.isoformat() != value:
        raise ValueError("日期必须为 YYYY-MM-DD 格式")
    return value


def main(argv: Sequence[str] | None = None) -> int:
    """命令行入口：采集、保存 raw.json、写入 SQLite。"""

    parser = argparse.ArgumentParser(description="采集 B 站综合热门公开数据")
    parser.add_argument(
        "--date",
        default=None,
        metavar="YYYY-MM-DD",
        help="采集日期标记，默认使用本地今天；可用于模拟跨天测试",
    )
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )
    try:
        crawl_date = _validated_crawl_date(args.date)
    except ValueError as exc:
        LOGGER.error("--date 参数非法：%s（收到 %r）", exc, args.date)
        return 2

    LOGGER.info("开始采集 B 站综合热门（第 1-%d 页，每页 %d 条）", MAX_PAGES, PAGE_SIZE)
    raw_document: dict[str, Any] = {}
    exit_code = 0
    rows: list[dict[str, Any]] = []
    try:
        rows, raw_document = collect_videos(raw_document, crawl_date=crawl_date)
    except CollectionError:
        LOGGER.exception("采集失败；已收到的原始响应仍会尝试保存，方便排查")
        exit_code = 1
    finally:
        try:
            save_raw(raw_document)
        except (OSError, TypeError, ValueError):
            LOGGER.exception("原始响应保存失败")
            exit_code = 1

    if exit_code:
        return exit_code

    if not rows:
        LOGGER.warning("采集成功但没有有效视频记录，保留现有数据，不执行清理")
    try:
        cleaned, written = write_videos(rows, crawl_date=crawl_date)
    except sqlite3.Error:
        LOGGER.exception("写入 SQLite 失败")
        return 1
    LOGGER.info(
        "采集层执行完成，清理旧数据 %d 条，写入 %d 条。下一步请运行 python processor.py",
        cleaned,
        written,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
