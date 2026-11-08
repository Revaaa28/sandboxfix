"""Sandbox backends for executing LLM-generated code.

One interface, two backends:

  DockerSandbox  production. Every run gets a fresh container with no
                 network, hard memory/CPU/pids caps, a read-only rootfs,
                 all capabilities dropped, no-new-privileges, running as
                 nobody (65534). The container is --rm destroyed afterwards
                 and the workdir is deleted. The inference API key is never
                 passed into the container environment.

  DevSandbox     LOCAL TESTING ONLY. *** NOT SECURE ***
                 Runs the code as a plain subprocess on the host with a
                 timeout and a few rlimits. It exists so the agent loop can
                 be developed/tested on machines without Docker. Never use
                 it in production: the code executes with the host user's
                 privileges.

Select with SANDBOX_BACKEND=dev ; anything else (default) uses Docker.
"""
import os
import resource
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass, field

DOCKER_IMAGE = os.environ.get("SANDBOX_IMAGE", "sandboxfix-sandbox:latest")
NOBODY = "65534:65534"


@dataclass
class RunResult:
    stdout: str = ""
    stderr: str = ""
    exit_code: int | None = None
    artifacts: dict = field(default_factory=dict)  # filename -> bytes
    duration_s: float = 0.0
    timed_out: bool = False


def backend_name():
    return os.environ.get("SANDBOX_BACKEND", "docker").lower()


def get_sandbox():
    if backend_name() == "dev":
        return DevSandbox()
    return DockerSandbox()


def _prepare_workdir(code, input_files):
    workdir = tempfile.mkdtemp(prefix="sandboxfix-")
    # mkdtemp makes the dir 0700 owned by the app user (root). The Docker
    # backend bind-mounts it at /work and runs the code as nobody (65534),
    # which then cannot even open main.py ("Permission denied"). The dir
    # is disposable — created per run and deleted right after — so open
    # it up: 65534 must traverse/read inputs and write artifacts back.
    os.chmod(workdir, 0o777)
    with open(os.path.join(workdir, "main.py"), "w", encoding="utf-8") as fh:
        fh.write(code)
    for name, data in input_files.items():
        safe = os.path.basename(name)
        with open(os.path.join(workdir, safe), "wb") as fh:
            fh.write(data)
    return workdir


def _collect_artifacts(workdir, input_files):
    artifacts = {}
    inputs = {os.path.basename(n) for n in input_files}
    for name in sorted(os.listdir(workdir)):
        path = os.path.join(workdir, name)
        if not os.path.isfile(path):
            continue
        if name == "main.py" or name in inputs:
            continue
        with open(path, "rb") as fh:
            artifacts[name] = fh.read()
    return artifacts


class DockerSandbox:
    """Production backend: one disposable, locked-down container per run."""

    def run(self, code, input_files, timeout_s=30):
        workdir = _prepare_workdir(code, input_files)
        name = "sandboxfix-" + uuid.uuid4().hex[:12]
        cmd = [
            "docker", "run", "--rm",
            "--name", name,
            "--network", "none",               # no network at all
            "--memory", "512m",                # hard RAM cap
            "--memory-swap", "512m",           # no swap escape
            "--cpus", "1",                     # one CPU
            "--pids-limit", "128",             # fork-bomb brake
            "--read-only",                     # rootfs immutable
            "--tmpfs", "/tmp:size=64m",        # small scratch space
            "--security-opt", "no-new-privileges",
            "--cap-drop", "ALL",               # no Linux capabilities
            "--user", NOBODY,                  # run as nobody
            "-v", f"{workdir}:/work",
            DOCKER_IMAGE,
            "python", "/work/main.py",
        ]
        result = RunResult()
        start = time.monotonic()
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
        )
        try:
            out, err = proc.communicate(timeout=timeout_s)
            result.stdout, result.stderr = out, err
            result.exit_code = proc.returncode
        except subprocess.TimeoutExpired:
            result.timed_out = True
            result.exit_code = -1
            # Kill the container itself, not just the docker client.
            subprocess.run(["docker", "kill", name],
                           capture_output=True, timeout=10)
            try:
                out, err = proc.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                out, err = proc.communicate()
            result.stdout, result.stderr = out or "", err or ""
            result.stderr += "\n[sandbox] killed after exceeding the time limit"
        result.duration_s = round(time.monotonic() - start, 3)
        result.artifacts = _collect_artifacts(workdir, input_files)
        shutil.rmtree(workdir, ignore_errors=True)  # lifecycle: destroy
        return result


class DevSandbox:
    """Local-dev backend. *** NOT SECURE — subprocess on the host. ***"""

    def run(self, code, input_files, timeout_s=30):
        workdir = _prepare_workdir(code, input_files)

        def _limits():
            # Backstop limits only; the wall-clock timeout is authoritative.
            resource.setrlimit(resource.RLIMIT_CPU, (timeout_s + 5, timeout_s + 10))
            resource.setrlimit(resource.RLIMIT_FSIZE, (64 * 1024 * 1024,) * 2)
            resource.setrlimit(resource.RLIMIT_NOFILE, (256, 256))

        result = RunResult()
        start = time.monotonic()
        proc = subprocess.Popen(
            [sys.executable, "main.py"],
            cwd=workdir,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            preexec_fn=_limits,
            start_new_session=True,  # own process group so we can kill children
        )
        try:
            out, err = proc.communicate(timeout=timeout_s)
            result.stdout, result.stderr = out, err
            result.exit_code = proc.returncode
        except subprocess.TimeoutExpired:
            result.timed_out = True
            result.exit_code = -1
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            out, err = proc.communicate()
            result.stdout, result.stderr = out or "", err or ""
            result.stderr += "\n[sandbox] killed after exceeding the time limit"
        result.duration_s = round(time.monotonic() - start, 3)
        result.artifacts = _collect_artifacts(workdir, input_files)
        shutil.rmtree(workdir, ignore_errors=True)
        return result
