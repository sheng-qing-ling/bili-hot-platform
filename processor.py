"""加工层：用 Pandas 计算派生特征，并通过 UPDATE 安全写回 SQLite。"""

from __future__ import annotations

import logging
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pandas as pd

from db import DB_PATH, get_connection, init_db

LOGGER = logging.getLogger(__name__)

DURATION_BIN_ORDER: tuple[str, ...] = (
    "<3min",
    "3-10min",
    "10-30min",
    ">30min",
)

DERIVED_COLUMNS: tuple[str, ...] = (
    "like_rate",
    "coin_rate",
    "fav_rate",
    "danmaku_density",
    "duration_bin",
    "title_len",
    "has_question",
    "has_number",
    "has_pronoun",
)

UPDATE_FEATURES_SQL = (
    f"UPDATE videos SET {', '.join(f'{column} = ?' for column in DERIVED_COLUMNS)} "
    "WHERE bvid = ?"
)

REQUIRED_SOURCE_COLUMNS: tuple[str, ...] = (
    "bvid",
    "title",
    "views",
    "likes",
    "coins",
    "favorites",
    "danmaku",
    "duration_sec",
)


def _numeric(series: pd.Series) -> pd.Series:
    """转成数值并把缺失值按 0 处理，避免脏数据中断整批加工。"""

    return pd.to_numeric(series, errors="coerce").fillna(0).astype("float64")


def _sql_value(value: Any) -> Any:
    """把 pandas/numpy 标量转换成 sqlite3 可绑定的 Python 值，NaN 写为 NULL。"""

    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    if hasattr(value, "item"):
        return value.item()
    return value


def build_features(videos: pd.DataFrame) -> pd.DataFrame:
    """根据原始字段计算全部派生列，不修改传入的 DataFrame。

    时长分箱采用左闭右开区间：[0,180)、[180,600)、[600,1800)、[1800,+∞)，
    对应 "<3min"、"3-10min"、"10-30min"、">30min" 四个标签。
    """

    missing_columns = [
        column for column in REQUIRED_SOURCE_COLUMNS if column not in videos.columns
    ]
    if missing_columns:
        raise ValueError(f"videos 缺少必要字段：{', '.join(missing_columns)}")

    features = pd.DataFrame({"bvid": videos["bvid"].astype(str)})
    views = _numeric(videos["views"])
    likes = _numeric(videos["likes"])
    coins = _numeric(videos["coins"])
    favorites = _numeric(videos["favorites"])
    danmaku = _numeric(videos["danmaku"])
    duration = _numeric(videos["duration_sec"])

    # where 把分母为 0 的位置变成 NaN，写库时统一转为 NULL。
    nonzero_views = views.where(views.ne(0))
    features["like_rate"] = likes / nonzero_views
    features["coin_rate"] = coins / nonzero_views
    features["fav_rate"] = favorites / nonzero_views
    nonzero_duration = duration.where(duration.ne(0))
    features["danmaku_density"] = danmaku / nonzero_duration

    duration_bin = pd.cut(
        duration,
        bins=[0, 180, 600, 1800, float("inf")],
        labels=list(DURATION_BIN_ORDER),
        right=False,
        ordered=True,
    )
    features["duration_bin"] = duration_bin.astype("object")

    title = videos["title"].fillna("").astype(str)
    features["title_len"] = title.str.len().astype("int64")
    features["has_question"] = title.str.contains(r"[?？]", regex=True).astype("int64")
    features["has_number"] = title.str.contains(r"\d", regex=True).astype("int64")
    features["has_pronoun"] = title.str.contains(r"[你我他]", regex=True).astype(
        "int64"
    )

    return features[["bvid", *DERIVED_COLUMNS]].reset_index(drop=True)


def _update_features(features: pd.DataFrame, db_path: Path) -> int:
    """只 UPDATE 派生列，绝不覆盖采集层写入的原始字段。"""

    parameters = [
        tuple(_sql_value(value) for value in record[1:]) + (str(record[0]),)
        for record in features[["bvid", *DERIVED_COLUMNS]].itertuples(
            index=False, name=None
        )
    ]
    with closing(get_connection(db_path)) as connection, connection:
        connection.executemany(UPDATE_FEATURES_SQL, parameters)
    return len(parameters)


def process_videos(db_path: Path = DB_PATH) -> int:
    """从 SQLite 读取全部视频，计算派生列并写回；返回加工的记录数。"""

    path = Path(db_path).expanduser().resolve()
    init_db(path)
    with closing(get_connection(path)) as connection:
        videos = pd.read_sql_query("SELECT * FROM videos", connection)

    if videos.empty:
        LOGGER.warning("videos 表为空，没有可加工的记录；请先运行 collector.py")
        return 0

    features = build_features(videos)
    processed = _update_features(features, path)
    LOGGER.info(
        "Pandas 加工完成，已更新 %d 条视频的 %d 个派生列",
        processed,
        len(DERIVED_COLUMNS),
    )
    return processed


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )
    LOGGER.info("开始加工 videos 表：读取原始字段并写回派生列")
    try:
        processed = process_videos()
    except (sqlite3.Error, ValueError, KeyError, TypeError):
        LOGGER.exception("数据加工失败")
        return 1
    LOGGER.info("加工层执行完成，共处理 %d 条。下一步请启动 FastAPI", processed)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
