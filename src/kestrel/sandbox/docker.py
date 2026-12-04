"""Run recipe code in a non-root container with no network or child processes.

Use a trusted Python image with ``/usr/bin/env`` and ``/usr/local/bin/python``, preferably
pinned by digest. The output bind mount and a bounded tmpfs are writable. The PID cap
prevents creating more processes or threads; it does not prevent replacing the process
inside the container.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

from kestrel.sandbox.base import (
    SANDBOX_ENV,
    SandboxJob,
    SandboxLimits,
    SandboxResult,
    SandboxUnavailable,
    finish,
    make_workspace,
    supervise,
)

DEFAULT_IMAGE = "python:3.12-slim"
NOBODY = "65534:65534"


def docker_argv(
    *,
    docker: str,
    image: str,
    name: str,
    inputs: Path,
    code: Path,
    output: Path,
    limits: SandboxLimits,
    user: str = NOBODY,
) -> list[str]:
    mem = f"{limits.memory_mb}m"
    fsize = max(limits.max_file_bytes, limits.max_stdout_bytes)
    argv = [docker, "run", "--rm", "--name", name, "--network", "none", "--read-only"]
    argv += ["--cap-drop", "ALL", "--security-opt", "no-new-privileges"]
    argv += ["--pids-limit", "1", "--memory", mem, "--memory-swap", mem, "--cpus", "1"]
    argv += ["--ulimit", f"fsize={fsize}:{fsize}"]
    argv += ["--ulimit", f"nofile={limits.max_open_files}:{limits.max_open_files}"]
    argv += ["--ulimit", "core=0:0", "--ulimit", f"cpu={limits.cpu_time_s}:{limits.cpu_time_s}"]
    argv += ["--user", user, "--tmpfs", "/tmp:rw,noexec,nosuid,size=64m"]
    argv += ["-v", f"{inputs}:/kestrel/inputs:ro", "-v", f"{code}:/kestrel/code:ro"]
    argv += ["-v", f"{output}:/kestrel/output:rw", "-w", "/kestrel/output"]
    # Docker also injects image and container defaults, so clear the environment inside it.
    argv += ["--entrypoint", "/usr/bin/env", image, "-i"]
    argv += [f"{k}={v}" for k, v in sorted(SANDBOX_ENV.items())]
    argv += ["/usr/local/bin/python", "-S", "-s", "-B", "/kestrel/code/main.py"]
    argv += ["/kestrel/inputs", "/kestrel/output"]
    return argv


class DockerSandbox:
    name = "docker"

    def __init__(self, image: str = DEFAULT_IMAGE, docker: str | None = None):
        self.image = image
        self.docker = docker or shutil.which("docker")

    @property
    def image_pinned(self) -> bool:
        return "@sha256:" in self.image

    def availability(self) -> tuple[bool, str]:
        if not self.docker:
            return False, "docker CLI not found"
        try:
            r = subprocess.run(
                [self.docker, "info", "--format", "{{.ServerVersion}}"],
                capture_output=True,
                text=True,
                timeout=10,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return False, f"docker not usable: {exc}"
        if r.returncode != 0:
            return False, "docker daemon not reachable"
        return True, f"docker {r.stdout.strip()} image={self.image}"

    def run(self, job: SandboxJob, output_dir: Path) -> SandboxResult:
        ok, reason = self.availability()
        if not ok or not self.docker:
            raise SandboxUnavailable(reason)
        ws = make_workspace(job)
        # Native Linux bind mounts preserve ownership so the caller must own generated files.
        if sys.platform == "linux" and os.geteuid() != 0:
            user = f"{os.geteuid()}:{os.getegid()}"
        else:
            user = NOBODY
            ws.output.chmod(0o777)
        name = f"kestrel-sbx-{uuid.uuid4().hex[:12]}"
        argv = docker_argv(
            docker=self.docker,
            image=self.image,
            name=name,
            inputs=ws.inputs,
            code=ws.code,
            output=ws.output,
            limits=job.limits,
            user=user,
        )
        docker = self.docker

        def kill() -> None:
            subprocess.run([docker, "kill", name], capture_output=True, timeout=30)

        try:
            sup = supervise(argv, env={}, cwd=ws.root, limits=job.limits, kill=kill)
            if sup.returncode == 137 and not sup.killed_reason:  # OOM-killed inside docker
                sup.killed_reason = f"killed (likely memory > {job.limits.memory_mb} MB)"
            return finish(self.name, job, sup, ws.output, output_dir)
        finally:
            ws.cleanup()
