import json
import queue
import subprocess
import threading


def hooks(executable, project, config=()):
    cmd = [executable, "app-server", *config]
    with subprocess.Popen(
        cmd,
        cwd=project,
        text=True,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    ) as p:
        items = queue.Queue()

        def read():
            for line in p.stdout:
                items.put(json.loads(line))

        threading.Thread(target=read, daemon=True).start()
        try:
            for req in (
                {
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "clientInfo": {"name": "study", "version": "1"},
                        "capabilities": {"experimentalApi": True},
                    },
                },
                {"method": "initialized"},
                {"id": 2, "method": "hooks/list", "params": {"cwds": [str(project)]}},
            ):
                p.stdin.write(json.dumps(req) + "\n")
            p.stdin.flush()
            while True:
                try:
                    msg = items.get(timeout=10)
                except queue.Empty as error:
                    raise RuntimeError("Codex hook discovery timed out") from error
                if msg.get("id") == 2:
                    return msg
        finally:
            p.terminate()
