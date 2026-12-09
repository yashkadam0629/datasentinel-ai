"""Docker sandbox behaviour. Skipped automatically when there is no Docker daemon or no sandbox image.

Build the image first:  docker build -f docker/sandbox.Dockerfile -t datasentinel-sandbox:latest .
"""
import subprocess

import pytest

from integrations.sandbox_executor import DockerPythonSandbox, SandboxUnavailableError


def _image_present() -> bool:
    try:
        return subprocess.run(["docker", "image", "inspect", "datasentinel-sandbox:latest"],
                              capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def test_unavailable_docker_raises_a_clear_error_instead_of_running_code_unsafely(monkeypatch):
    monkeypatch.setattr(DockerPythonSandbox, "available", staticmethod(lambda: False))
    with pytest.raises(SandboxUnavailableError):
        DockerPythonSandbox().run("print('hi')")


needs_docker = pytest.mark.skipif(not (DockerPythonSandbox.available() and _image_present()),
                                  reason="Docker daemon or datasentinel-sandbox image not available")


@needs_docker
def test_runs_code_and_returns_output():
    r = DockerPythonSandbox().run("import pandas as pd; print(pd.DataFrame({'a':[1,2]}).a.sum())")
    assert r.returncode == 0 and r.stdout.strip() == "3"


@needs_docker
def test_network_is_blocked():
    r = DockerPythonSandbox().run("import urllib.request\nurllib.request.urlopen('http://example.com', timeout=3)")
    assert r.returncode != 0


@needs_docker
def test_filesystem_is_read_only():
    r = DockerPythonSandbox().run("open('/work/x.txt','w').write('x')")
    assert r.returncode != 0


@needs_docker
def test_timeout_is_enforced():
    r = DockerPythonSandbox(timeout_seconds=2).run("import time; time.sleep(60)")
    assert r.timed_out
