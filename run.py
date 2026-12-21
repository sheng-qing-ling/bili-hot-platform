"""一键启动脚本：按需准备数据，同时启动 FastAPI 和 Streamlit。"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import time
import webbrowser
from collections.abc import Sequence
from contextlib import closing
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

LOGGER = logging.getLogger("run")

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "data" / "bilibili.db"
COLLECTOR_SCRIPT = BASE_DIR / "collector.py"
PROCESSOR_SCRIPT = BASE_DIR / "processor.py"
DASHBOARD_SCRIPT = BASE_DIR / "dashboard.py"

DEFAULT_HOST = "127.0.0.1"
DEFAULT_API_PORT = 8000
DEFAULT_DASHBOARD_PORT = 8501
API_STARTUP_TIMEOUT = 30.0
DASHBOARD_STARTUP_TIMEOUT = 45.0
POLL_INTERVAL = 0.25


class StartupError(RuntimeError):
    """启动前检查、数据准备或服务拉起失败。"""


def database_state(db_path: Path | None = None) -> str:
    """返回 collect / process / ready，用最少读取判断启动前要做什么。"""

    path = Path(db_path) if db_path is not None else DB_PATH
    if not path.is_file():
        return "collect"
    try:
        # 只读 URI 确保状态检查不会悄悄创建或修改数据库。
        uri = f"{path.resolve().as_uri()}?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=2.0)) as connection:
            has_table = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'videos'"
            ).fetchone()
            if has_table is None:
                return "collect"
            total = connection.execute("SELECT COUNT(*) FROM videos").fetchone()[0]
            if total == 0:
                return "collect"
            # duration_bin 和三个标题特征在加工后必定非空，适合判断加工是否完成。
            incomplete = connection.execute(
                """
                SELECT COUNT(*) FROM videos
                WHERE duration_bin IS NULL
                   OR title_len IS NULL
                   OR has_question IS NULL
                   OR has_number IS NULL
                   OR has_pronoun IS NULL
                """
            ).fetchone()[0]
            return "process" if incomplete else "ready"
    except sqlite3.Error as exc:
        LOGGER.warning("读取数据库状态失败（%s）：%s；将尝试重新采集", path, exc)
        return "collect"


def _child_environment() -> dict[str, str]:
    """子进程继承当前环境，并确保日志及时刷新。"""

    environment = os.environ.copy()
    environment["PYTHONUNBUFFERED"] = "1"
    return environment


def _run_step(script: Path, label: str, extra_args: Sequence[str] = ()) -> None:
    """以当前 Python 解释器运行采集或加工脚本，失败时中断启动。"""

    LOGGER.info("开始%s：%s", label, script.name)
    command = [sys.executable, str(script), *extra_args]
    try:
        result = subprocess.run(
            command,
            cwd=BASE_DIR,
            env=_child_environment(),
            check=False,
        )
    except OSError as exc:
        raise StartupError(f"无法启动 {script.name}：{exc}") from exc
    if result.returncode != 0:
        raise StartupError(
            f"{label}失败（{script.name} 退出码 {result.returncode}），请查看上方日志。"
        )
    LOGGER.info("%s完成", label)


def _has_existing_data(db_path: Path) -> bool:
    """只读检查 videos 表是否存在且非空；查询失败时视为没有数据。"""

    path = Path(db_path)
    if not path.is_file():
        return False
    try:
        uri = f"{path.resolve().as_uri()}?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=2.0)) as connection:
            has_table = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'videos'"
            ).fetchone()
            if has_table is None:
                return False
            total = connection.execute("SELECT COUNT(*) FROM videos").fetchone()[0]
            return bool(total > 0)
    except sqlite3.Error as exc:
        LOGGER.warning("只读检查现有数据失败（%s）：%s；视为没有数据", path, exc)
        return False


def prepare_data(
    refresh: bool = False,
    db_path: Path | None = None,
    date: str | None = None,
) -> None:
    """每次启动都采集并加工；refresh 保留仅为兼容旧命令，不再改变行为。

    采集失败但库中已有数据时继续启动；无现有数据时重新抛出 StartupError。
    """

    path = Path(db_path) if db_path is not None else DB_PATH
    state = database_state(path)
    LOGGER.info("当前数据库状态：%s；每次启动都会采集最新数据", state)
    collector_args = ["--date", date] if date else []
    try:
        _run_step(COLLECTOR_SCRIPT, "采集数据", extra_args=collector_args)
    except StartupError as exc:
        if _has_existing_data(path):
            LOGGER.warning("采集失败原因：%s", exc)
            LOGGER.warning("采集失败，将使用现有数据继续启动；看板会显示当前数据日期")
        else:
            raise

    _run_step(PROCESSOR_SCRIPT, "加工数据")

    if database_state(path) != "ready":
        raise StartupError(
            "数据准备结束后数据库仍为空或派生列不完整，"
            "请检查 collector.py / processor.py 的日志。"
        )


def _port_number(value: str) -> int:
    """argparse 的端口类型校验。"""

    try:
        port = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("端口必须是整数") from exc
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("端口必须在 1-65535 之间")
    return port


def build_parser() -> argparse.ArgumentParser:
    """构造命令行参数解析器。"""

    parser = argparse.ArgumentParser(
        description="B站综合热门数据分析中台一键启动脚本",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "常用示例：\n"
            "  python run.py                        # 自动检查数据并启动两个服务\n"
            "  python run.py --date 2026-12-22    # 模拟指定日期采集\n"
            "  python run.py --refresh              # 强制重新采集、加工后启动\n"
            "  python run.py --prepare-only         # 只准备数据，不启动服务\n"
            "  python run.py --refresh --prepare-only\n"
            "  python run.py --api-port 8001 --dashboard-port 8502 --no-browser\n"
            "\n启动后按 Ctrl+C 可同时关闭 FastAPI 和 Streamlit。"
        ),
    )
    parser.add_argument(
        "--host",
        default=DEFAULT_HOST,
        help=f"两个服务的监听地址（默认 {DEFAULT_HOST}）",
    )
    parser.add_argument(
        "--api-port",
        type=_port_number,
        default=DEFAULT_API_PORT,
        help=f"FastAPI 端口（默认 {DEFAULT_API_PORT}）",
    )
    parser.add_argument(
        "--dashboard-port",
        type=_port_number,
        default=DEFAULT_DASHBOARD_PORT,
        help=f"Streamlit 端口（默认 {DEFAULT_DASHBOARD_PORT}）",
    )
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="启动或准备数据前，强制执行 collector.py 和 processor.py",
    )
    parser.add_argument(
        "--prepare-only",
        action="store_true",
        help="只检查并按需准备数据，不启动 FastAPI 和 Streamlit",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="启动成功后不自动打开浏览器",
    )
    parser.add_argument(
        "--date",
        default=None,
        help="透传给 collector.py 的 --date，格式 YYYY-MM-DD；不传则使用本地今天",
    )
    return parser


def _connect_host(bind_host: str) -> str:
    """把监听地址转为本机可连接的探测地址。"""

    host = bind_host.strip().strip("[]")
    if host == "0.0.0.0":
        return "127.0.0.1"
    if host == "::":
        return "::1"
    return host


def _display_host(bind_host: str) -> str:
    """生成浏览器地址使用的 host，IPv6 地址自动加方括号。"""

    host = _connect_host(bind_host)
    if ":" in host and not host.startswith("["):
        return f"[{host}]"
    return host


def _port_in_use(bind_host: str, port: int) -> bool:
    """尝试连接端口，判断是否已有服务在监听。"""

    try:
        with socket.create_connection((_connect_host(bind_host), port), timeout=0.25):
            return True
    except OSError:
        return False


def ensure_ports_free(bind_host: str, api_port: int, dashboard_port: int) -> None:
    """启动前检查端口，给出可直接操作的错误提示。"""

    if api_port == dashboard_port:
        raise StartupError("FastAPI 端口和 Streamlit 端口不能相同")
    checks = (
        ("FastAPI", api_port),
        ("Streamlit", dashboard_port),
    )
    for service, port in checks:
        if _port_in_use(bind_host, port):
            raise StartupError(
                f"{service} 端口 {port} 已被占用。请关闭占用该端口的程序，"
                f"或改用其他端口启动，例如：python run.py --api-port 8001 "
                "--dashboard-port 8502"
            )


def _http_ok(url: str) -> bool:
    """请求健康检查地址，返回是否已可访问。"""

    try:
        with urlopen(url, timeout=1.0) as response:
            return 200 <= response.status < 400
    except (URLError, TimeoutError, OSError, ValueError):
        return False


def _wait_until_ready(
    service: str,
    url: str,
    process: subprocess.Popen[bytes],
    timeout: float,
) -> None:
    """等待服务 HTTP 就绪；若子进程提前退出则立即报错。"""

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        return_code = process.poll()
        if return_code is not None:
            raise StartupError(
                f"{service} 进程提前退出（退出码 {return_code}），请查看上方日志。"
            )
        if _http_ok(url):
            return
        time.sleep(POLL_INTERVAL)
    raise StartupError(f"{service} 在 {timeout:.0f} 秒内未就绪：{url}")


def _start_process(
    name: str,
    command: list[str],
    environment: dict[str, str],
) -> subprocess.Popen[bytes]:
    """用当前 Python 环境启动一个服务子进程。"""

    LOGGER.info("正在启动 %s：%s", name, " ".join(command))
    try:
        if os.name == "nt":
            return subprocess.Popen(
                command,
                cwd=BASE_DIR,
                env=environment,
                creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
            )
        return subprocess.Popen(
            command,
            cwd=BASE_DIR,
            env=environment,
            start_new_session=True,
        )
    except OSError as exc:
        raise StartupError(f"无法启动 {name}：{exc}") from exc


def _stop_processes(processes: list[tuple[str, subprocess.Popen[bytes]]]) -> None:
    """先 terminate，超时后 kill，确保退出时不遗留服务进程。"""

    for name, process in reversed(processes):
        if process.poll() is not None:
            continue
        LOGGER.info("正在停止 %s...", name)
        try:
            process.terminate()
        except OSError:
            LOGGER.exception("停止 %s 时发生错误", name)
            continue
        try:
            process.wait(timeout=8.0)
        except subprocess.TimeoutExpired:
            LOGGER.warning("%s 未在 8 秒内退出，强制结束", name)
            process.kill()
            try:
                process.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                LOGGER.error("%s 强制结束后仍未退出，请手动检查该进程", name)


def _open_browser(url: str) -> None:
    """尽力打开浏览器；没有图形环境时只提示手动访问。"""

    try:
        opened = webbrowser.open(url, new=2, autoraise=True)
    except Exception:  # 浏览器调用属于可选步骤，失败不应影响已经启动的服务。
        LOGGER.warning("自动打开浏览器失败，请手动访问：%s", url, exc_info=True)
        return
    if opened:
        LOGGER.info("已尝试自动打开浏览器：%s", url)
    else:
        LOGGER.info("未能自动打开浏览器，请手动访问：%s", url)


def _raise_keyboard_interrupt(_signum: int, _frame: object) -> None:
    """把 Windows 的 Ctrl+Break / POSIX 的 SIGTERM 转为正常退出流程。"""

    raise KeyboardInterrupt


def serve(
    host: str = DEFAULT_HOST,
    api_port: int = DEFAULT_API_PORT,
    dashboard_port: int = DEFAULT_DASHBOARD_PORT,
    no_browser: bool = False,
) -> int:
    """启动 FastAPI 与 Streamlit，运行到 Ctrl+C 或任一服务退出。"""

    api_url = f"http://{_display_host(host)}:{api_port}"
    dashboard_url = f"http://{_display_host(host)}:{dashboard_port}"
    processes: list[tuple[str, subprocess.Popen[bytes]]] = []

    try:
        ensure_ports_free(host, api_port, dashboard_port)
        environment = _child_environment()

        api_process = _start_process(
            "FastAPI",
            [
                sys.executable,
                "-m",
                "uvicorn",
                "api:app",
                "--host",
                host,
                "--port",
                str(api_port),
            ],
            environment,
        )
        processes.append(("FastAPI", api_process))
        LOGGER.info("等待 FastAPI 就绪：%s/api/summary", api_url)
        _wait_until_ready(
            "FastAPI", f"{api_url}/api/summary", api_process, API_STARTUP_TIMEOUT
        )

        dashboard_environment = environment.copy()
        dashboard_environment["BILI_API_BASE"] = api_url
        dashboard_process = _start_process(
            "Streamlit",
            [
                sys.executable,
                "-m",
                "streamlit",
                "run",
                str(DASHBOARD_SCRIPT),
                "--server.address",
                host,
                "--server.port",
                str(dashboard_port),
                "--server.headless",
                "true",
                "--browser.gatherUsageStats",
                "false",
            ],
            dashboard_environment,
        )
        processes.append(("Streamlit", dashboard_process))
        LOGGER.info("等待 Streamlit 就绪：%s", dashboard_url)
        _wait_until_ready(
            "Streamlit",
            f"{dashboard_url}/_stcore/health",
            dashboard_process,
            DASHBOARD_STARTUP_TIMEOUT,
        )

        LOGGER.info("=" * 68)
        LOGGER.info("启动成功，服务正在运行：")
        LOGGER.info("  数据看板：%s", dashboard_url)
        LOGGER.info("  接口文档：%s/docs", api_url)
        LOGGER.info("  健康入口：%s/", api_url)
        LOGGER.info("按 Ctrl+C 可同时关闭 FastAPI 和 Streamlit")
        LOGGER.info("=" * 68)
        if not no_browser:
            _open_browser(dashboard_url)

        while True:
            for name, process in processes:
                return_code = process.poll()
                if return_code is not None:
                    LOGGER.error(
                        "%s 已退出（退出码 %s），正在停止其他服务", name, return_code
                    )
                    return 1
            time.sleep(0.5)
    except KeyboardInterrupt:
        LOGGER.info("收到退出信号，正在停止服务...")
        return 0
    finally:
        _stop_processes(processes)


def main(argv: Sequence[str] | None = None) -> int:
    """命令行入口。"""

    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(message)s",
    )

    host = args.host.strip()
    if not host:
        parser.error("--host 不能为空")
    if args.api_port == args.dashboard_port:
        parser.error("--api-port 与 --dashboard-port 不能相同")
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, _raise_keyboard_interrupt)
    if os.name != "nt" and hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _raise_keyboard_interrupt)

    try:
        if args.prepare_only:
            prepare_data(refresh=args.refresh, date=args.date)
            LOGGER.info("数据准备完成。")
            return 0

        # 先检查端口，避免端口被占用时仍花时间采集；serve 内还会再次检查。
        ensure_ports_free(host, args.api_port, args.dashboard_port)
        prepare_data(refresh=args.refresh, date=args.date)
        return serve(
            host=host,
            api_port=args.api_port,
            dashboard_port=args.dashboard_port,
            no_browser=args.no_browser,
        )
    except StartupError as exc:
        LOGGER.error("%s", exc)
        return 1
    except KeyboardInterrupt:
        LOGGER.info("已取消启动。")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
