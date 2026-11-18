"""Local, read-only HTTP API over Kestrel run directories (optional ``api`` extra).

Run with ``python -m kestrel.api --runs-dir .kestrel/runs``. FastAPI/uvicorn are imported only
by ``kestrel.api.app`` and ``kestrel.api.__main__``; ``paths``, ``schemas``, and ``store`` work
with the base install.
"""
