"""Python code checks and Docker-isolated execution. Never runs LLM code on the host."""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


class SandboxUnavailableError(RuntimeError):
    """Docker is not available, so Python code cannot be executed safely."""


@dataclass
class SandboxResult:
    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool = False


def check_python_syntax(code: str) -> tuple[bool, str]:
    """Compile (without executing) to catch syntax errors."""
    try:
        compile(code, "<proposed_fix>", "exec")
        return True, "Python compiles successfully"
    except SyntaxError as exc:
        return False, f"SyntaxError: {exc.msg} (line {exc.lineno})"


class DockerPythonSandbox:
    """Runs a script in a locked-down container: no network, read-only FS, CPU/mem/pid limits."""

    def __init__(self, image: str = "datasentinel-sandbox:latest", memory: str = "256m",
                 cpus: str = "1", timeout_seconds: int = 30) -> None:
        self.image, self.memory, self.cpus, self.timeout = image, memory, cpus, timeout_seconds

    @staticmethod
    def available() -> bool:
        if not shutil.which("docker"):
            return False
        try:
            return subprocess.run(["docker", "info"], capture_output=True, timeout=10).returncode == 0
        except (subprocess.SubprocessError, OSError):
            return False

    def run(self, code: str, files: Optional[dict[str, str | bytes]] = None) -> SandboxResult:
        if not self.available():
            raise SandboxUnavailableError("Docker is not available; Python fixes cannot be executed safely.")
        name = f"ds-sandbox-{uuid.uuid4().hex[:12]}"
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "script.py").write_text(code)
            for fname, content in (files or {}).items():
                p = Path(tmp, Path(fname).name)
                p.write_bytes(content if isinstance(content, bytes) else content.encode())
            cmd = ["docker", "run", "--rm", "--name", name, "--network", "none", "--memory", self.memory,
                   "--cpus", self.cpus, "--pids-limit", "64", "--read-only", "--cap-drop", "ALL",
                   "--security-opt", "no-new-privileges", "-v", f"{tmp}:/work:ro", "-w", "/work",
                   self.image, "python", "script.py"]
            try:
                r = subprocess.run(cmd, capture_output=True, text=True, timeout=self.timeout + 10)
                return SandboxResult(r.returncode, r.stdout[-20000:], r.stderr[-20000:])
            except subprocess.TimeoutExpired:
                subprocess.run(["docker", "rm", "-f", name], capture_output=True)
                return SandboxResult(-1, "", f"Timed out after {self.timeout}s", timed_out=True)
