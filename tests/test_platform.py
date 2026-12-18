"""核心行为回归测试：采集展平、重试降级、Pandas 加工和 API 契约。"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from fastapi.testclient import TestClient

import api
import collector
import processor
from db import get_connection, init_db


def make_item(
    bvid: str,
    *,
    title: str = "Python 3 个技巧？",
    views: int = 1000,
    likes: int = 100,
    coins: int = 50,
    favorites: int = 20,
    danmaku: int = 20,
    duration: int = 600,
    up_name: str = "测试UP",
    up_mid: int = 10001,
    partition_top: str = "知识",
    partition_v2: str = "计算机技术",
    reason_type: int = 3,
) -> dict[str, Any]:
    """构造贴近 B 站热门接口结构的最小测试样本。"""

    return {
        "bvid": bvid,
        "aid": 90001,
        "title": title,
        "desc": "原始简介",
        "pic": "http://i0.hdslb.com/test.jpg",
        "cid": 80001,
        "owner": {"name": up_name, "mid": up_mid},
        "tname": "计算机技术",
        "tnamev2": partition_v2,
        "pid_name_v2": partition_top,
        "tid": 188,
        "duration": duration,
        "stat": {
            "view": views,
            "like": likes,
            "coin": coins,
            "favorite": favorites,
            "danmaku": danmaku,
            "share": 10,
            "reply": 8,
            "dislike": 1,
            "now_rank": 5,
            "his_rank": 2,
        },
        "pubdate": 1_700_000_000,
        "dimension": {"width": 1920, "height": 1080},
        "pub_location": "上海",
        "copyright": 1,
        "rcmd_reason": {"content": "高赞推荐", "reason_type": reason_type},
    }


def seed_database(db_path: Path, items: list[dict[str, Any]]) -> None:
    rows = [
        collector.extract_video(item, "popular", "2026-01-01T00:00:00+00:00")
        for item in items
    ]
    collector.write_videos([row for row in rows if row is not None], db_path)
    processor.process_videos(db_path)


def test_extract_rcmd_reason_handles_all_declared_shapes() -> None:
    assert collector.extract_rcmd_reason(
        {"rcmd_reason": {"content": "人气飙升", "reason_type": 1}}
    ) == ("人气飙升", 1)
    assert collector.extract_rcmd_reason({"rcmd_reason": {"content": "高赞"}}) == (
        "高赞",
        0,
    )
    assert collector.extract_rcmd_reason({"rcmd_reason": "编辑推荐"}) == (
        "编辑推荐",
        0,
    )
    assert collector.extract_rcmd_reason({"rcmd_reason": None}) == ("", 0)
    assert collector.extract_rcmd_reason({}) == ("", 0)


def test_extract_video_flattens_nested_objects_and_keeps_rank_compatibility() -> None:
    item = make_item("BV1test000001")
    row = collector.extract_video(item, "popular", "2026-01-01T00:00:00+00:00")
    assert row is not None
    assert row["up_name"] == "测试UP"
    assert row["views"] == 1000
    assert row["now_rank"] == 5
    assert row["his_rank"] == 2
    assert row["dimension_width"] == 1920
    assert row["pubdate"] == "2023-11-14T22:13:20+00:00"
    assert row["pubdate_ts"] == 1_700_000_000
    assert row["rcmd_reason"] == "高赞推荐"
    assert row["rcmd_reason_type"] == 3
    assert row["source"] == "popular"

    item["now_rank"] = 7
    top_level = collector.extract_video(item, "ranking", "2026-01-01T00:00:00+00:00")
    assert top_level is not None
    assert top_level["now_rank"] == 7
    assert top_level["source"] == "ranking"


def test_extract_video_is_defensive_for_missing_fields() -> None:
    row = collector.extract_video(
        {"bvid": "BV1minimal001"}, "popular", "2026-01-01T00:00:00+00:00"
    )
    assert row is not None
    assert row["title"] == ""
    assert row["views"] == 0
    assert row["partition_top"] is None
    assert row["dimension_width"] is None
    assert row["rcmd_reason"] == ""
    assert row["pubdate"] is None
    assert collector.extract_video({"bvid": ""}, "popular", "t") is None
    assert collector.extract_video("not-a-dict", "popular", "t") is None


def test_retry_budget_and_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    waits: list[float] = []
    calls: list[dict[str, Any]] = []

    def fake_fetch(url: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        calls.append(dict(params or {}))
        return {"code": 0, "message": "OK", "data": {"v_voucher": "soft-risk"}}

    monkeypatch.setattr(collector, "fetch_json", fake_fetch)
    with pytest.raises(collector.CollectionError, match="重试 8 次后仍失败"):
        collector._fetch_with_retry(
            "popular",
            1,
            collector.PRIMARY_URL,
            {"ps": 50, "pn": 1},
            sleep_fn=waits.append,
        )

    assert len(calls) == 9  # 1 次首次请求 + 8 次重试
    assert waits == [2.0, 3.5, 5.0, 6.5, 8.0, 9.5, 11.0, 12.5]


def test_primary_collects_three_pages_with_two_polite_pauses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pauses: list[float] = []

    def fake_fetch(url: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        assert url == collector.PRIMARY_URL
        page = int((params or {})["pn"])
        return {
            "code": 0,
            "data": {"list": [make_item(f"BV1page00000{page}")], "no_more": page >= 3},
        }

    monkeypatch.setattr(collector, "fetch_json", fake_fetch)
    monkeypatch.setattr(
        collector,
        "_polite_pause",
        lambda: (
            pauses.append(collector.MIN_INTERVAL_SECONDS)
            or collector.MIN_INTERVAL_SECONDS
        ),
    )
    rows, document = collector.collect_videos()

    assert [row["source"] for row in rows] == ["popular", "popular", "popular"]
    assert [entry["page"] for entry in document["responses"]] == [1, 2, 3]
    assert document["fallback_used"] is False
    assert pauses == [1.5, 1.5]


def test_fallback_is_used_once_after_primary_retry_exhaustion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def fake_fetch(url: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        calls.append(url)
        if url == collector.PRIMARY_URL:
            return {"code": -412, "message": "request blocked", "data": None}
        return {"code": 0, "data": {"list": [make_item("BV1fallback001")]}}

    monkeypatch.setattr(collector, "fetch_json", fake_fetch)
    monkeypatch.setattr(collector.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(collector.random, "uniform", lambda low, high: low)
    rows, document = collector.collect_videos()

    assert calls.count(collector.PRIMARY_URL) == 9
    assert calls.count(collector.FALLBACK_URL) == 1
    assert document["fallback_used"] is True
    assert "code=-412" in document["fallback_reason"]
    assert [entry["source"] for entry in document["responses"]] == ["ranking"]
    assert [row["source"] for row in rows] == ["ranking"]


def test_build_features_boundaries_flags_and_zero_denominators() -> None:
    frame = pd.DataFrame(
        {
            "bvid": ["BV1", "BV2", "BV3", "BV4", "BV5"],
            "title": [
                "Python 3 个技巧？",
                "你学会了吗",
                "2026 我来了",
                "他来了",
                "标题",
            ],
            "views": [100, 0, 200, 50, 0],
            "likes": [10, 5, 20, 0, 0],
            "coins": [5, 1, 10, 0, 0],
            "favorites": [2, 1, 20, 0, 0],
            "danmaku": [4, 7, 20, 0, 0],
            "duration_sec": [179, 180, 600, 1800, 0],
        }
    )
    features = processor.build_features(frame).set_index("bvid")

    assert features.loc["BV1", "like_rate"] == pytest.approx(0.1)
    assert features.loc["BV1", "coin_rate"] == pytest.approx(0.05)
    assert features.loc["BV1", "fav_rate"] == pytest.approx(0.02)
    assert features.loc["BV1", "danmaku_density"] == pytest.approx(4 / 179)
    assert pd.isna(features.loc["BV2", "like_rate"])
    assert features.loc["BV2", "danmaku_density"] == pytest.approx(7 / 180)
    assert pd.isna(features.loc["BV5", "like_rate"])
    assert pd.isna(features.loc["BV5", "danmaku_density"])

    assert features["duration_bin"].tolist() == [
        "<3min",
        "3-10min",
        "10-30min",
        ">30min",
        "<3min",
    ]
    assert features.loc["BV1", "title_len"] == len("Python 3 个技巧？")
    assert features["has_question"].tolist() == [1, 0, 0, 0, 0]
    assert features["has_number"].tolist() == [1, 0, 1, 0, 0]
    assert features["has_pronoun"].tolist() == [0, 1, 1, 1, 0]


def test_processor_updates_features_without_losing_raw_fields(tmp_path: Path) -> None:
    db_path = tmp_path / "data" / "test.db"
    item = make_item("BV1persist0001", views=1000, likes=100, coins=50, favorites=20)
    seed_database(db_path, [item])

    with closing(get_connection(db_path)) as connection:
        stored = dict(connection.execute("SELECT * FROM videos").fetchone())
    assert stored["desc"] == "原始简介"
    assert stored["up_name"] == "测试UP"
    assert stored["rcmd_reason_type"] == 3
    assert stored["like_rate"] == pytest.approx(0.1)
    assert stored["coin_rate"] == pytest.approx(0.05)
    assert stored["fav_rate"] == pytest.approx(0.02)
    assert stored["duration_bin"] == "10-30min"
    assert stored["has_number"] == 1

    assert processor.process_videos(db_path) == 1
    with closing(get_connection(db_path)) as connection:
        count = connection.execute("SELECT COUNT(*) FROM videos").fetchone()[0]
        updated = dict(connection.execute("SELECT * FROM videos").fetchone())
    assert count == 1
    assert updated["desc"] == "原始简介"
    assert updated["like_rate"] == pytest.approx(0.1)


def test_processor_handles_empty_database(tmp_path: Path) -> None:
    db_path = tmp_path / "empty.db"
    assert processor.process_videos(db_path) == 0
    with closing(get_connection(db_path)) as connection:
        assert connection.execute("SELECT COUNT(*) FROM videos").fetchone()[0] == 0


def _api_items() -> list[dict[str, Any]]:
    return [
        make_item(
            "BVA",
            views=1000,
            likes=100,
            coins=50,
            favorites=20,
            duration=100,
            up_name="UP甲",
            up_mid=1,
            partition_top="知识",
            reason_type=3,
        ),
        make_item(
            "BVB",
            views=2000,
            likes=200,
            coins=100,
            favorites=50,
            duration=300,
            up_name="UP甲",
            up_mid=1,
            partition_top="知识",
            reason_type=0,
        ),
        make_item(
            "BVC",
            views=500,
            likes=50,
            coins=10,
            favorites=5,
            duration=700,
            up_name="UP丙",
            up_mid=3,
            partition_top="游戏",
            partition_v2="单机游戏",
            reason_type=0,
        ),
        make_item(
            "BVD",
            title="只有分区回退",
            views=0,
            likes=0,
            coins=0,
            favorites=0,
            duration=0,
            up_name="UP乙",
            up_mid=2,
            partition_top="",
            partition_v2="单机游戏",
            reason_type=0,
        ),
        make_item(
            "BVE",
            views=4000,
            likes=400,
            coins=400,
            favorites=200,
            duration=3600,
            up_name="UP乙",
            up_mid=2,
            partition_top="生活",
            partition_v2="日常",
            reason_type=0,
        ),
    ]


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    db_path = tmp_path / "api.db"
    monkeypatch.setattr(api, "DB_PATH", db_path)
    seed_database(db_path, _api_items())
    return TestClient(api.app)


def test_openapi_uses_required_title(client: TestClient) -> None:
    response = client.get("/openapi.json")
    assert response.status_code == 200
    assert response.json()["info"]["title"] == "B站综合热门数据分析中台"


def test_summary_stats(client: TestClient) -> None:
    payload = client.get("/api/summary").json()
    assert payload["total_videos"] == 5
    assert payload["avg_views"] == pytest.approx(1500.0)
    assert payload["avg_like_rate"] == pytest.approx(0.1)
    assert payload["avg_coin_rate"] == pytest.approx(0.055)
    assert payload["up_count"] == 3


def test_by_partition_filters_and_partition_v2_fallback(client: TestClient) -> None:
    all_rows = client.get("/api/by-partition").json()
    by_name = {row["partition"]: row for row in all_rows}
    assert by_name["知识"]["video_count"] == 2
    assert by_name["知识"]["avg_views"] == pytest.approx(1500.0)
    assert by_name["知识"]["avg_duration_sec"] == pytest.approx(200.0)
    assert by_name["单机游戏"]["video_count"] == 1
    assert by_name["单机游戏"]["avg_like_rate"] is None

    filtered = client.get(
        "/api/by-partition", params={"partition": "知识", "min_views": 1500}
    ).json()
    assert len(filtered) == 1
    assert filtered[0]["video_count"] == 1
    assert filtered[0]["avg_views"] == pytest.approx(2000.0)

    no_match = client.get("/api/by-partition", params={"min_views": 999_999_999}).json()
    assert no_match == []


def test_up_ranking_orders_by_appearances_and_honours_limit(client: TestClient) -> None:
    rows = client.get("/api/up-ranking", params={"limit": 10}).json()
    assert [row["up_name"] for row in rows[:2]] == ["UP乙", "UP甲"]
    assert rows[0]["video_count"] == 2
    assert rows[0]["avg_views"] == pytest.approx(2000.0)
    assert (
        client.get("/api/up-ranking", params={"limit": 1}).json()[0]["up_name"]
        == "UP乙"
    )
    assert client.get("/api/up-ranking", params={"limit": 0}).status_code == 422


def test_videos_filter_sort_limit_and_whitelist(client: TestClient) -> None:
    rows = client.get(
        "/api/videos",
        params={
            "partition": "知识",
            "min_views": 1500,
            "sort_by": "views",
            "sort_order": "asc",
            "limit": 10,
        },
    ).json()
    assert [row["bvid"] for row in rows] == ["BVB"]
    assert rows[0]["like_rate"] == pytest.approx(0.1)
    assert "desc" in rows[0] and "dimension_width" in rows[0]

    top_two = client.get("/api/videos", params={"sort_by": "views", "limit": 2}).json()
    assert [row["bvid"] for row in top_two] == ["BVE", "BVB"]

    invalid = client.get(
        "/api/videos", params={"sort_by": "views; DROP TABLE videos; --"}
    )
    assert invalid.status_code == 400
    assert client.get("/api/summary").json()["total_videos"] == 5
    assert (
        client.get("/api/videos", params={"sort_by": "no_such_column"}).status_code
        == 400
    )
    assert client.get("/api/videos", params={"limit": 501}).status_code == 422


def test_duration_partition_returns_full_grid(client: TestClient) -> None:
    rows = client.get("/api/duration-partition").json()
    assert len(rows) == 16  # 4 个分区 × 4 个时长分箱
    assert sum(row["video_count"] for row in rows) == 5
    index = {(row["duration_bin"], row["partition"]): row for row in rows}
    assert index[(">30min", "生活")]["video_count"] == 1
    assert index[(">30min", "生活")]["avg_views"] == pytest.approx(4000.0)
    assert index[("<3min", "单机游戏")]["video_count"] == 1
    assert index[("<3min", "单机游戏")]["avg_views"] == pytest.approx(0.0)
    assert index[("<3min", "单机游戏")]["avg_like_rate"] is None
    assert index[("10-30min", "知识")]["video_count"] == 0

    filtered = client.get(
        "/api/duration-partition", params={"partition": "知识"}
    ).json()
    assert len(filtered) == 4
    assert sum(row["video_count"] for row in filtered) == 2


def test_rcmd_comparison_uses_type_three_mask(client: TestClient) -> None:
    rows = client.get("/api/rcmd-comparison").json()
    assert len(rows) == 2
    annotated, others = rows
    assert annotated["video_count"] == 1
    assert annotated["avg_views"] == pytest.approx(1000.0)
    assert annotated["avg_like_rate"] == pytest.approx(0.1)
    assert others["video_count"] == 4
    assert others["avg_views"] == pytest.approx(1625.0)
    assert others["avg_coin_rate"] == pytest.approx(0.17 / 3, abs=1e-6)


def test_empty_database_never_crashes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "brand-new.db"
    monkeypatch.setattr(api, "DB_PATH", db_path)
    init_db(db_path)
    client = TestClient(api.app)

    assert client.get("/api/summary").json() == {
        "total_videos": 0,
        "avg_views": None,
        "avg_like_rate": None,
        "avg_coin_rate": None,
        "up_count": 0,
    }
    assert client.get("/api/by-partition").json() == []
    assert client.get("/api/up-ranking").json() == []
    assert client.get("/api/videos").json() == []
    assert client.get("/api/duration-partition").json() == []
    assert client.get("/api/rcmd-comparison").json() == []


def test_insert_or_replace_keeps_bvid_unique(tmp_path: Path) -> None:
    db_path = tmp_path / "upsert.db"
    init_db(db_path)
    first = collector.extract_video(make_item("BV1same0000001"), "popular", "t1")
    second = collector.extract_video(
        make_item("BV1same0000001", title="新标题", views=9999), "popular", "t2"
    )
    assert first is not None and second is not None
    assert collector.write_videos([first, second], db_path) == 2
    with closing(get_connection(db_path)) as connection:
        rows = connection.execute(
            "SELECT bvid, title, views, crawl_time FROM videos"
        ).fetchall()
    assert len(rows) == 1
    assert rows[0]["title"] == "新标题"
    assert rows[0]["views"] == 9999
    assert rows[0]["crawl_time"] == "t2"


def test_init_db_creates_all_expected_columns(tmp_path: Path) -> None:
    db_path = tmp_path / "schema.db"
    init_db(db_path)
    with closing(sqlite3.connect(db_path)) as connection:
        columns = [row[1] for row in connection.execute("PRAGMA table_info(videos)")]
    assert columns[:5] == ["bvid", "aid", "title", "desc", "pic"]
    assert columns[-9:] == list(processor.DERIVED_COLUMNS)
    assert len(columns) == 42
