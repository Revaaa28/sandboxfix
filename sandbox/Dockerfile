# SandboxFix execution sandbox: the ONLY thing generated code ever runs in.
# Deliberately minimal: python + pandas + matplotlib, nothing else.
# All isolation (no network, caps, read-only rootfs, non-root user) is applied
# at `docker run` time by app/sandbox.py — see the DockerSandbox flags there.
FROM python:3.12-slim

RUN pip install --no-cache-dir pandas matplotlib

WORKDIR /work
