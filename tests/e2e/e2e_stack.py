"""Start and stop the Docker Compose stack for the end-to-end test (I1-15).

Uses only the Docker CLI through `subprocess`. The stack runs under the throwaway project
`e2e`, so it never touches a developer's own containers or volumes.
"""

import os
import socket
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
COMPOSE_FILE = ROOT / "deploy" / "docker-compose.yml"
ENV_FILE = ROOT / ".env.example"  # placeholders only; never a real .env
PROJECT = "e2e"
# The test talks to 127.0.0.1 and must bypass any proxy.
_PROXY_VARS = ("ALL_PROXY", "HTTPS_PROXY", "HTTP_PROXY", "all_proxy", "https_proxy", "http_proxy")


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def read_env_value(name: str) -> str:
    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        if line.startswith(f"{name}="):
            return line.split("=", 1)[1]
    raise KeyError(name)


class Stack:
    def __init__(self, proxy_port: int) -> None:
        self.proxy_port = proxy_port
        self.env = {k: v for k, v in os.environ.items() if k not in _PROXY_VARS}
        self.env["KONG_PROXY_PORT"] = str(proxy_port)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.proxy_port}"

    def compose(self, *args: str, timeout: int = 900) -> subprocess.CompletedProcess[str]:
        cmd = [
            "docker",
            "compose",
            "--env-file",
            str(ENV_FILE),
            "-f",
            str(COMPOSE_FILE),
            "-p",
            PROJECT,
            "--profile",
            "services",
            *args,
        ]
        return subprocess.run(  # noqa: S603
            cmd,
            cwd=ROOT,
            env=self.env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=timeout,
            check=False,
        )

    def up(self) -> None:
        result = self.compose("up", "-d", "--build", "--wait", "--wait-timeout", "300")
        if result.returncode != 0:
            raise RuntimeError(f"compose up failed:\n{result.stdout}\n{result.stderr}")
        self.rebuild_projection()

    def rebuild_projection(self, tenant: str = "rest_42") -> None:
        """Fill Conversation's menu projection from Catalog's snapshot (SAD 8.3); the chat
        pipeline retrieves from it, so every chat test needs it."""
        result = self.compose(
            "exec",
            "-T",
            "conversation-svc",
            "python",
            "-m",
            "conversation_service.rebuild_projection",
            "--tenant",
            tenant,
            timeout=300,
        )
        if result.returncode != 0:
            raise RuntimeError(f"projection rebuild failed:\n{result.stdout}\n{result.stderr}")

    def down(self) -> None:
        self.compose("down", "-v", "--rmi", "local", "--remove-orphans")

    def psql(self, database: str, sql: str) -> list[list[str]]:
        """Run one query as the superuser inside the postgres container; rows of text cells."""
        result = self.compose(
            "exec",
            "-T",
            "postgres",
            "psql",
            "-U",
            "postgres",
            "-d",
            database,
            "-At",
            "-F",
            "|",
            "-c",
            sql,
        )
        if result.returncode != 0:
            raise RuntimeError(f"psql failed: {result.stderr}")
        return [line.split("|") for line in result.stdout.splitlines() if line]

    def logs(self, service: str) -> str:
        result = self.compose("logs", "--no-color", "--no-log-prefix", service)
        return result.stdout + result.stderr
