"""run.py 的单元测试：数据库状态、准备步骤、参数与子进程清理。"""

from __future__ import annotations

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


@pytest.mark.parametrize(
    ("refresh", "states", "expected"),
    [
        (False, ["ready"], []),
        (False, ["process", "ready"], [run.PROCESSOR_SCRIPT]),
        (
            False,
            ["collect", "ready"],
            [run.COLLECTOR_SCRIPT, run.PROCESSOR_SCRIPT],
        ),
        (True, ["ready"], [run.COLLECTOR_SCRIPT, run.PROCESSOR_SCRIPT]),
    ],
)
def test_prepare_data_runs_only_required_steps(
    monkeypatch: pytest.MonkeyPatch,
    refresh: bool,
    states: list[str],
    expected: list[Path],
) -> None:
    remaining = iter(states)
    calls: list[Path] = []
    monkeypatch.setattr(run, "database_state", lambda _path=None: next(remaining))
    monkeypatch.setattr(run, "_run_step", lambda script, _label: calls.append(script))

    run.prepare_data(refresh=refresh, db_path=Path("unused.db"))

    assert calls == expected


def test_prepare_data_fails_if_database_still_incomplete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    states = iter(["process", "process"])
    monkeypatch.setattr(run, "database_state", lambda _path=None: next(states))
    monkeypatch.setattr(run, "_run_step", lambda _script, _label: None)

    with pytest.raises(run.StartupError, match="派生列不完整"):
        run.prepare_data(db_path=Path("unused.db"))


def test_run_step_raises_on_nonzero_exit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        run.subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(returncode=1),
    )
    with pytest.raises(run.StartupError, match="退出码 1"):
        run._run_step(run.COLLECTOR_SCRIPT, "采集数据")


def test_parser_defaults_and_custom_ports() -> None:
    parser = run.build_parser()
    defaults = parser.parse_args([])
    assert defaults.host == "127.0.0.1"
    assert defaults.api_port == 8000
    assert defaults.dashboard_port == 8501
    assert defaults.refresh is False
    assert defaults.prepare_only is False
    assert defaults.no_browser is False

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
        ]
    )
    assert options.host == "0.0.0.0"
    assert options.api_port == 8001
    assert options.dashboard_port == 8502
    assert options.refresh is True
    assert options.prepare_only is True
    assert options.no_browser is True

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
    prepared: list[bool] = []
    monkeypatch.setattr(
        run,
        "prepare_data",
        lambda refresh=False, db_path=None: prepared.append(refresh),
    )

    def fail_serve(**_kwargs: Any) -> int:
        raise AssertionError("--prepare-only 不应启动服务")

    monkeypatch.setattr(run, "serve", fail_serve)

    assert run.main(["--prepare-only", "--refresh"]) == 0
    assert prepared == [True]
