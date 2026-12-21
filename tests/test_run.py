"""run.py 的单元测试：数据库状态、准备步骤、参数与子进程清理。"""

from __future__ import annotations

import logging
import socket
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import run
from db import get_connection, init_db


def test_database_state_distinguishes_missing_empty_partial_and_ready(
    tmp_path: Path,
) -> None:
    missing = tmp_path / "missing.db"
    assert run.database_state(missing) == "collect"
    assert not missing.exists()

    empty = tmp_path / "empty.db"
    init_db(empty)
    assert run.database_state(empty) == "collect"

    with closing(get_connection(empty)) as connection, connection:
        connection.execute(
            "INSERT INTO videos (bvid, title) VALUES ('BV1state000001', '测试')"
        )
    assert run.database_state(empty) == "process"

    with closing(get_connection(empty)) as connection, connection:
        connection.execute(
            """
            UPDATE videos
            SET duration_bin = '<3min', title_len = 2,
                has_question = 0, has_number = 0, has_pronoun = 0
            WHERE bvid = 'BV1state000001'
            """
        )
    assert run.database_state(empty) == "ready"

    with closing(get_connection(empty)) as connection, connection:
        connection.execute("DELETE FROM videos")
    assert run.database_state(empty) == "collect"


def test_database_state_handles_corrupt_database(tmp_path: Path) -> None:
    corrupt = tmp_path / "corrupt.db"
    corrupt.write_text("this is not sqlite", encoding="utf-8")
    assert run.database_state(corrupt) == "collect"


@pytest.mark.parametrize("refresh", [False, True])
def test_prepare_data_always_collects_and_processes_even_when_ready(
    monkeypatch: pytest.MonkeyPatch, refresh: bool
) -> None:
    states = iter(["ready", "ready"])
    calls: list[tuple[Path, list[str]]] = []
    monkeypatch.setattr(run, "database_state", lambda _path=None: next(states))

    def fake_step(script: Path, _label: str, extra_args: tuple[str, ...] = ()) -> None:
        calls.append((script, list(extra_args)))

    monkeypatch.setattr(run, "_run_step", fake_step)

    run.prepare_data(refresh=refresh, db_path=Path("unused.db"), date="2026-12-22")

    assert calls == [
        (run.COLLECTOR_SCRIPT, ["--date", "2026-12-22"]),
        (run.PROCESSOR_SCRIPT, []),
    ]


def test_prepare_data_collector_failure_with_existing_data_continues(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    calls: list[Path] = []
    monkeypatch.setattr(run, "database_state", lambda _path=None: "ready")
    monkeypatch.setattr(run, "_has_existing_data", lambda _path: True)

    def fake_step(script: Path, _label: str, extra_args: tuple[str, ...] = ()) -> None:
        if script == run.COLLECTOR_SCRIPT:
            raise run.StartupError("模拟断网")
        calls.append(script)

    monkeypatch.setattr(run, "_run_step", fake_step)
    caplog.set_level(logging.WARNING, logger="run")

    run.prepare_data(db_path=Path("unused.db"))

    assert calls == [run.PROCESSOR_SCRIPT]
    assert "采集失败，将使用现有数据继续启动；看板会显示当前数据日期" in caplog.text


def test_prepare_data_collector_failure_without_existing_data_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_step(script: Path, _label: str, extra_args: tuple[str, ...] = ()) -> None:
        if script == run.COLLECTOR_SCRIPT:
            raise run.StartupError("模拟断网")
        raise AssertionError("采集失败且无旧数据时不应继续加工")

    monkeypatch.setattr(run, "database_state", lambda _path=None: "collect")
    monkeypatch.setattr(run, "_has_existing_data", lambda _path: False)
    monkeypatch.setattr(run, "_run_step", fake_step)

    with pytest.raises(run.StartupError, match="模拟断网"):
        run.prepare_data(db_path=Path("unused.db"))


def test_prepare_data_fails_if_database_still_incomplete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    states = iter(["process", "process"])
    monkeypatch.setattr(run, "database_state", lambda _path=None: next(states))
    monkeypatch.setattr(run, "_run_step", lambda *_args, **_kwargs: None)

    with pytest.raises(run.StartupError, match="派生列不完整"):
        run.prepare_data(db_path=Path("unused.db"))


def test_run_step_passes_extra_args_and_raises_on_nonzero_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    def fake_run(command: list[str], **kwargs: Any) -> SimpleNamespace:
        captured["command"] = command
        captured["kwargs"] = kwargs
        return SimpleNamespace(returncode=1)

    monkeypatch.setattr(run.subprocess, "run", fake_run)
    with pytest.raises(run.StartupError, match="退出码 1"):
        run._run_step(
            run.COLLECTOR_SCRIPT, "采集数据", extra_args=["--date", "2026-12-22"]
        )
    assert captured["command"] == [
        sys.executable,
        str(run.COLLECTOR_SCRIPT),
        "--date",
        "2026-12-22",
    ]
    assert captured["kwargs"]["cwd"] == run.BASE_DIR


def test_has_existing_data_checks_real_table_without_creating_file(
    tmp_path: Path,
) -> None:
    missing = tmp_path / "missing.db"
    assert run._has_existing_data(missing) is False
    assert not missing.exists()

    empty = tmp_path / "empty.db"
    init_db(empty)
    assert run._has_existing_data(empty) is False
    with closing(get_connection(empty)) as connection, connection:
        connection.execute(
            "INSERT INTO videos (bvid, title) VALUES ('BV1check000001', '检查')"
        )
    assert run._has_existing_data(empty) is True

    corrupt = tmp_path / "corrupt.db"
    corrupt.write_text("not sqlite", encoding="utf-8")
    assert run._has_existing_data(corrupt) is False


def test_parser_defaults_and_custom_ports() -> None:
    parser = run.build_parser()
    defaults = parser.parse_args([])
    assert defaults.host == "127.0.0.1"
    assert defaults.api_port == 8000
    assert defaults.dashboard_port == 8501
    assert defaults.refresh is False
    assert defaults.prepare_only is False
    assert defaults.no_browser is False
    assert defaults.date is None

    options = parser.parse_args(
        [
            "--host",
            "0.0.0.0",
            "--api-port",
            "8001",
            "--dashboard-port",
            "8502",
            "--refresh",
            "--prepare-only",
            "--no-browser",
            "--date",
            "2026-12-22",
        ]
    )
    assert options.host == "0.0.0.0"
    assert options.api_port == 8001
    assert options.dashboard_port == 8502
    assert options.refresh is True
    assert options.prepare_only is True
    assert options.no_browser is True
    assert options.date == "2026-12-22"

    for invalid in ("0", "65536", "not-a-port"):
        with pytest.raises(SystemExit):
            parser.parse_args(["--api-port", invalid])


def test_display_host_helpers() -> None:
    assert run._connect_host("0.0.0.0") == "127.0.0.1"
    assert run._connect_host("::") == "::1"
    assert run._display_host("127.0.0.1") == "127.0.0.1"
    assert run._display_host("::1") == "[::1]"


def test_ensure_ports_free_rejects_same_or_occupied_port() -> None:
    with pytest.raises(run.StartupError, match="不能相同"):
        run.ensure_ports_free("127.0.0.1", 8000, 8000)

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        occupied_port = int(listener.getsockname()[1])
        with pytest.raises(run.StartupError, match="已被占用"):
            run.ensure_ports_free("127.0.0.1", occupied_port, 65534)


def test_wait_until_ready_detects_early_process_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeProcess:
        def poll(self) -> int:
            return 2

    process: Any = FakeProcess()
    with pytest.raises(run.StartupError, match="提前退出"):
        run._wait_until_ready("测试服务", "http://127.0.0.1:1/health", process, 1.0)


def test_stop_processes_terminates_child() -> None:
    child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
    )
    try:
        run._stop_processes([("测试子进程", child)])
        assert child.poll() is not None
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5.0)


def test_main_prepare_only_skips_serve(monkeypatch: pytest.MonkeyPatch) -> None:
    prepared: list[tuple[bool, str | None]] = []
    monkeypatch.setattr(
        run,
        "prepare_data",
        lambda refresh=False, db_path=None, date=None: prepared.append((refresh, date)),
    )

    def fail_serve(**_kwargs: Any) -> int:
        raise AssertionError("--prepare-only 不应启动服务")

    monkeypatch.setattr(run, "serve", fail_serve)

    assert run.main(["--prepare-only", "--refresh", "--date", "2026-12-22"]) == 0
    assert prepared == [(True, "2026-12-22")]


def test_main_normal_branch_checks_ports_then_passes_date(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[Any] = []
    monkeypatch.setattr(
        run,
        "ensure_ports_free",
        lambda *_args: events.append("ports"),
    )
    monkeypatch.setattr(
        run,
        "prepare_data",
        lambda refresh=False, db_path=None, date=None: events.append(
            ("prepare", refresh, date)
        ),
    )

    def fake_serve(**kwargs: Any) -> int:
        events.append(("serve", kwargs))
        return 0

    monkeypatch.setattr(run, "serve", fake_serve)

    exit_code = run.main(
        [
            "--date",
            "2026-12-22",
            "--api-port",
            "8001",
            "--dashboard-port",
            "8502",
            "--no-browser",
        ]
    )

    assert exit_code == 0
    assert events[0] == "ports"
    assert events[1] == ("prepare", False, "2026-12-22")
    assert events[2] == (
        "serve",
        {
            "host": "127.0.0.1",
            "api_port": 8001,
            "dashboard_port": 8502,
            "no_browser": True,
        },
    )
