"""SQLite 存储层：统一维护数据库路径、连接和 videos 表结构。"""

from __future__ import annotations

import logging
import sqlite3
from contextlib import closing
from pathlib import Path

LOGGER = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "bilibili.db"
RAW_PATH = DATA_DIR / "raw.json"

CREATE_VIDEOS_SQL = """
CREATE TABLE IF NOT EXISTS videos (
    bvid              TEXT PRIMARY KEY,
    aid               INTEGER,
    title             TEXT NOT NULL,
    desc              TEXT,
    pic               TEXT,
    cid               INTEGER,
    up_name           TEXT,
    up_mid            INTEGER,
    partition         TEXT,
    partition_v2      TEXT,
    partition_top     TEXT,
    tid               INTEGER,
    duration_sec      INTEGER,
    views             INTEGER,
    likes             INTEGER,
    coins             INTEGER,
    favorites         INTEGER,
    danmaku           INTEGER,
    shares            INTEGER,
    replies           INTEGER,
    dislike           INTEGER,
    now_rank          INTEGER,
    his_rank          INTEGER,
    pubdate           TEXT,
    pubdate_ts        INTEGER,
    rcmd_reason       TEXT,
    rcmd_reason_type  INTEGER,
    dimension_width   INTEGER,
    dimension_height  INTEGER,
    ip_location       TEXT,
    copyright         INTEGER,
    source            TEXT,
    crawl_time        TEXT,
    like_rate         REAL,
    coin_rate         REAL,
    fav_rate          REAL,
    danmaku_density   REAL,
    duration_bin      TEXT,
    title_len         INTEGER,
    has_question      INTEGER,
    has_number        INTEGER,
    has_pronoun       INTEGER
);
"""

# 常用筛选和分组字段建立索引；索引不改变原始表结构。
CREATE_INDEXES_SQL = """
CREATE INDEX IF NOT EXISTS idx_videos_partition_top ON videos(partition_top);
CREATE INDEX IF NOT EXISTS idx_videos_partition_v2 ON videos(partition_v2);
CREATE INDEX IF NOT EXISTS idx_videos_up_mid ON videos(up_mid);
CREATE INDEX IF NOT EXISTS idx_videos_views ON videos(views);
CREATE INDEX IF NOT EXISTS idx_videos_pubdate_ts ON videos(pubdate_ts);
"""


def get_connection(db_path: Path = DB_PATH) -> sqlite3.Connection:
    """创建独立连接；调用方负责提交/回滚并关闭连接。"""

    path = Path(db_path).expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=30.0)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA busy_timeout = 5000")
    return connection


def init_db(db_path: Path = DB_PATH) -> None:
    """建表并创建查询索引；重复调用是幂等的。"""

    path = Path(db_path).expanduser().resolve()
    with closing(get_connection(path)) as connection:
        connection.executescript(CREATE_VIDEOS_SQL)
        connection.executescript(CREATE_INDEXES_SQL)
        connection.commit()
    LOGGER.info("SQLite 数据库已初始化：%s", path)


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )
    init_db()
