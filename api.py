"""后端服务层：FastAPI 暴露分析接口，每次请求实时读取 SQLite。"""

from __future__ import annotations

import logging
from contextlib import closing
from pathlib import Path
from typing import Any, Literal

import pandas as pd
from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel

from db import DB_PATH, get_connection, init_db
from processor import DURATION_BIN_ORDER

LOGGER = logging.getLogger(__name__)

# 接口排序只允许映射到下列内部列；请求参数本身绝不会拼进 SQL。
SORT_WHITELIST: dict[str, str] = {
    "views": "_views_num",
    "likes": "likes",
    "coins": "coins",
    "favorites": "favorites",
    "danmaku": "danmaku",
    "shares": "shares",
    "replies": "replies",
    "like_rate": "_like_rate_num",
    "coin_rate": "_coin_rate_num",
    "fav_rate": "_fav_rate_num",
    "danmaku_density": "_danmaku_density_num",
    "duration_sec": "_duration_num",
    "pubdate_ts": "pubdate_ts",
    "title_len": "title_len",
}


class SummaryResponse(BaseModel):
    total_videos: int
    avg_views: float | None = None
    avg_like_rate: float | None = None
    avg_coin_rate: float | None = None
    up_count: int
    data_date: str | None = None


class PartitionStat(BaseModel):
    partition: str
    video_count: int
    avg_views: float | None = None
    avg_like_rate: float | None = None
    avg_duration_sec: float | None = None


class UpRankingItem(BaseModel):
    up_name: str
    up_mid: int | None = None
    video_count: int
    avg_views: float | None = None


class DurationPartitionItem(BaseModel):
    duration_bin: str
    partition: str
    video_count: int
    avg_views: float | None = None
    avg_like_rate: float | None = None


class RcmdComparisonItem(BaseModel):
    group: str
    video_count: int
    avg_views: float | None = None
    avg_like_rate: float | None = None
    avg_coin_rate: float | None = None
    avg_fav_rate: float | None = None


app = FastAPI(
    title="B站综合热门数据分析中台",
    description=(
        "课程大作业后端：实时读取 SQLite 中的 videos 表，使用 Pandas 完成筛选、"
        "分组和排序。派生列由 processor.py 预先写回。"
    ),
    version="1.0.0",
)

# 无数据时也保证 videos 表存在；各接口每次请求都会重新建立数据库连接。
init_db(DB_PATH)


def _numeric_column(frame: pd.DataFrame, column: str) -> pd.Series:
    """返回 float64 数值列；列缺失时返回同索引的全 NaN 列。"""

    if column not in frame.columns:
        return pd.Series(float("nan"), index=frame.index, dtype="float64")
    return pd.to_numeric(frame[column], errors="coerce").astype("float64")


def _text_column(frame: pd.DataFrame, column: str) -> pd.Series:
    """把可能为空的文本列统一成去首尾空格的字符串。"""

    if column not in frame.columns:
        return pd.Series("", index=frame.index, dtype="object")
    return frame[column].fillna("").astype(str).str.strip()


def _analysis_partition(frame: pd.DataFrame) -> pd.Series:
    """分析口径：优先一级大类 partition_top，缺失时退到新版二级 partition_v2。"""

    top = _text_column(frame, "partition_top")
    version_two = _text_column(frame, "partition_v2")
    partition = top.where(top.ne(""), version_two)
    return partition.where(partition.ne(""), "未知分区")


def _load_videos(db_path: Path | None = None) -> pd.DataFrame:
    """每次调用都打开新连接并读取全表，不做跨请求缓存。"""

    path = Path(db_path) if db_path is not None else Path(DB_PATH)
    init_db(path)
    with closing(get_connection(path)) as connection:
        return pd.read_sql_query(
            "SELECT * FROM videos WHERE crawl_date = "
            "(SELECT MAX(crawl_date) FROM videos)",
            connection,
        )


def _prepare_videos(
    frame: pd.DataFrame,
    partition: str | None = None,
    min_views: int = 0,
) -> pd.DataFrame:
    """构造内部分析列并应用公共筛选，不改变传入的 DataFrame。"""

    work = frame.copy()
    work["_partition"] = _analysis_partition(work)
    work["_views_num"] = _numeric_column(work, "views").fillna(0.0)
    work["_duration_num"] = _numeric_column(work, "duration_sec").fillna(0.0)
    work["_like_rate_num"] = _numeric_column(work, "like_rate")
    work["_coin_rate_num"] = _numeric_column(work, "coin_rate")
    work["_fav_rate_num"] = _numeric_column(work, "fav_rate")
    work["_danmaku_density_num"] = _numeric_column(work, "danmaku_density")

    if partition is not None and partition.strip():
        work = work[work["_partition"].eq(partition.strip())]
    work = work[work["_views_num"].ge(min_views)]
    return work


def _rounded(value: Any, digits: int = 6) -> float | None:
    """把 NaN/NA 转为 None，并限制返回的小数位数。"""

    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        return None
    return round(float(value), digits)


def _optional_int(value: Any) -> int | None:
    """把可能因 NULL 变成浮点数的整型列还原为 int 或 None。"""

    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        return None
    return int(value)


def _records(frame: pd.DataFrame) -> list[dict[str, Any]]:
    """把 DataFrame 转成严格 JSON 可序列化的字典列表（NaN -> null）。"""

    if frame.empty:
        return []
    clean = frame.astype(object).where(pd.notna(frame), None)
    records: list[dict[str, Any]] = []
    for raw_record in clean.to_dict(orient="records"):
        record: dict[str, Any] = {}
        for key, value in raw_record.items():
            record[key] = value.item() if hasattr(value, "item") else value
        records.append(record)
    return records


@app.get("/", tags=["服务信息"], summary="服务入口")
def read_root() -> dict[str, Any]:
    """返回服务名称、接口文档和主要接口路径。"""

    return {
        "name": "B站综合热门数据分析中台",
        "version": "1.0.0",
        "docs": "/docs",
        "endpoints": [
            "/api/summary",
            "/api/by-partition",
            "/api/up-ranking",
            "/api/videos",
            "/api/duration-partition",
            "/api/rcmd-comparison",
        ],
    }


@app.get(
    "/api/summary",
    response_model=SummaryResponse,
    tags=["分析接口"],
    summary="整体概览指标",
)
def get_summary() -> SummaryResponse:
    """返回视频总数、平均播放、平均点赞率、平均投币率和上榜 UP 主数。"""

    work = _prepare_videos(_load_videos())
    if work.empty:
        return SummaryResponse(
            total_videos=0,
            avg_views=None,
            avg_like_rate=None,
            avg_coin_rate=None,
            up_count=0,
            data_date=None,
        )

    valid_up_mid = _numeric_column(work, "up_mid")
    up_count = int(valid_up_mid[valid_up_mid > 0].nunique())
    data_date: str | None = None
    if "crawl_date" in work.columns and not work.empty:
        dates = work["crawl_date"].dropna().astype(str)
        dates = dates[dates.ne("")]
        if not dates.empty:
            data_date = str(dates.max())
    return SummaryResponse(
        total_videos=len(work),
        avg_views=_rounded(work["_views_num"].mean(), 2),
        avg_like_rate=_rounded(work["_like_rate_num"].mean()),
        avg_coin_rate=_rounded(work["_coin_rate_num"].mean()),
        up_count=up_count,
        data_date=data_date,
    )


@app.get(
    "/api/by-partition",
    response_model=list[PartitionStat],
    tags=["分析接口"],
    summary="分区统计",
)
def get_by_partition(
    partition: str | None = Query(
        default=None,
        description="精确匹配分析分区：partition_top，缺失时退回 partition_v2",
    ),
    min_views: int = Query(default=0, ge=0, description="最低播放量（含）"),
) -> list[PartitionStat]:
    """返回筛选后各分区的视频数、平均播放、平均点赞率、平均时长。"""

    work = _prepare_videos(_load_videos(), partition=partition, min_views=min_views)
    if work.empty:
        return []

    grouped = (
        work.groupby("_partition", as_index=False, dropna=False)
        .agg(
            video_count=("bvid", "size"),
            avg_views=("_views_num", "mean"),
            avg_like_rate=("_like_rate_num", "mean"),
            avg_duration_sec=("_duration_num", "mean"),
        )
        .sort_values(
            ["avg_views", "_partition"],
            ascending=[False, True],
            na_position="last",
            kind="mergesort",
        )
    )
    return [
        PartitionStat(
            partition=str(row["_partition"]),
            video_count=int(row["video_count"]),
            avg_views=_rounded(row["avg_views"], 2),
            avg_like_rate=_rounded(row["avg_like_rate"]),
            avg_duration_sec=_rounded(row["avg_duration_sec"], 2),
        )
        for _, row in grouped.iterrows()
    ]


@app.get(
    "/api/up-ranking",
    response_model=list[UpRankingItem],
    tags=["分析接口"],
    summary="UP 主上榜次数排行",
)
def get_up_ranking(
    limit: int = Query(default=10, ge=1, le=100, description="返回前 N 名"),
) -> list[UpRankingItem]:
    """返回上榜次数 Top N 的 UP 主及其平均播放量。"""

    work = _prepare_videos(_load_videos())
    if work.empty:
        return []

    work["_up_name"] = _text_column(work, "up_name").replace("", "未知UP主")
    work["_up_mid_num"] = _numeric_column(work, "up_mid")
    grouped = (
        work.groupby(["_up_mid_num", "_up_name"], as_index=False, dropna=False)
        .agg(video_count=("bvid", "size"), avg_views=("_views_num", "mean"))
        .sort_values(
            ["video_count", "avg_views", "_up_name"],
            ascending=[False, False, True],
            na_position="last",
            kind="mergesort",
        )
        .head(limit)
    )
    return [
        UpRankingItem(
            up_name=str(row["_up_name"]),
            up_mid=_optional_int(row["_up_mid_num"]),
            video_count=int(row["video_count"]),
            avg_views=_rounded(row["avg_views"], 2),
        )
        for _, row in grouped.iterrows()
    ]


@app.get(
    "/api/videos",
    response_model=list[dict[str, Any]],
    tags=["分析接口"],
    summary="视频明细列表",
)
def get_videos(
    partition: str | None = Query(
        default=None,
        description="精确匹配分析分区：partition_top，缺失时退回 partition_v2",
    ),
    min_views: int = Query(default=0, ge=0, description="最低播放量（含）"),
    sort_by: str = Query(
        default="views",
        description=f"排序字段（白名单）：{', '.join(SORT_WHITELIST)}",
    ),
    sort_order: Literal["asc", "desc"] = Query(default="desc", description="排序方向"),
    limit: int = Query(default=50, ge=1, le=500, description="返回条数上限"),
) -> list[dict[str, Any]]:
    """按筛选条件返回明细；sort_by 仅允许映射到固定白名单列。"""

    sort_column = SORT_WHITELIST.get(sort_by)
    if sort_column is None:
        allowed = ", ".join(SORT_WHITELIST)
        raise HTTPException(
            status_code=400,
            detail=f"不支持的 sort_by={sort_by!r}；可选值：{allowed}",
        )

    work = _prepare_videos(_load_videos(), partition=partition, min_views=min_views)
    if work.empty:
        return []

    ordered = (
        work.sort_values(
            sort_column,
            ascending=sort_order == "asc",
            na_position="last",
            kind="mergesort",
        )
        .head(limit)
        .drop(columns=[column for column in work.columns if column.startswith("_")])
    )
    return _records(ordered)


@app.get(
    "/api/duration-partition",
    response_model=list[DurationPartitionItem],
    tags=["分析接口"],
    summary="时长分箱 × 分区交叉统计",
)
def get_duration_partition(
    partition: str | None = Query(
        default=None,
        description="精确匹配分析分区：partition_top，缺失时退回 partition_v2",
    ),
    min_views: int = Query(default=0, ge=0, description="最低播放量（含）"),
) -> list[DurationPartitionItem]:
    """返回完整的分区 × 四个时长分箱网格；无视频的格子计数为 0。"""

    work = _prepare_videos(_load_videos(), partition=partition, min_views=min_views)
    work = work[work["duration_bin"].isin(DURATION_BIN_ORDER)]
    if work.empty:
        return []

    partitions = sorted(work["_partition"].dropna().astype(str).unique().tolist())
    full_index = pd.MultiIndex.from_product(
        [list(DURATION_BIN_ORDER), partitions],
        names=["duration_bin", "_partition"],
    )
    grouped = (
        work.groupby(["duration_bin", "_partition"], observed=True)
        .agg(
            video_count=("bvid", "size"),
            avg_views=("_views_num", "mean"),
            avg_like_rate=("_like_rate_num", "mean"),
        )
        .reindex(full_index)
        .reset_index()
    )
    grouped["video_count"] = grouped["video_count"].fillna(0).astype(int)
    return [
        DurationPartitionItem(
            duration_bin=str(row["duration_bin"]),
            partition=str(row["_partition"]),
            video_count=int(row["video_count"]),
            avg_views=_rounded(row["avg_views"], 2),
            avg_like_rate=_rounded(row["avg_like_rate"]),
        )
        for _, row in grouped.iterrows()
    ]


@app.get(
    "/api/rcmd-comparison",
    response_model=list[RcmdComparisonItem],
    tags=["分析接口"],
    summary="高点赞推荐标注与互动率对比",
)
def get_rcmd_comparison() -> list[RcmdComparisonItem]:
    """按 rcmd_reason_type=3 分组，比较被标注高点赞的视频与其他视频。"""

    work = _prepare_videos(_load_videos())
    if work.empty:
        return []

    reason_type = _numeric_column(work, "rcmd_reason_type").fillna(0.0)
    segments = (
        ("高点赞标注（type=3）", work[reason_type.eq(3)]),
        ("其他视频", work[~reason_type.eq(3)]),
    )
    results: list[RcmdComparisonItem] = []
    for group_name, subset in segments:
        results.append(
            RcmdComparisonItem(
                group=group_name,
                video_count=len(subset),
                avg_views=(
                    _rounded(subset["_views_num"].mean(), 2)
                    if not subset.empty
                    else None
                ),
                avg_like_rate=(
                    _rounded(subset["_like_rate_num"].mean())
                    if not subset.empty
                    else None
                ),
                avg_coin_rate=(
                    _rounded(subset["_coin_rate_num"].mean())
                    if not subset.empty
                    else None
                ),
                avg_fav_rate=(
                    _rounded(subset["_fav_rate_num"].mean())
                    if not subset.empty
                    else None
                ),
            )
        )
    return results


if __name__ == "__main__":
    import uvicorn

    logging.basicConfig(level=logging.INFO)
    uvicorn.run("api:app", host="127.0.0.1", port=8000, reload=False)
