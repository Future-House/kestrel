"""Run the Pi replay and write private, standalone browser reviews."""

import argparse
import json
import os
import shutil
import subprocess
from pathlib import Path

FIXTURES = Path(__file__).resolve().parent


def dump(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def replay(out):
    agent = out / "agent"
    project = out / "project"
    for directory in (agent, project):
        directory.mkdir()
    provider = FIXTURES.parents[1] / "tests/fixtures/runtime_pi_provider.ts"
    dump(
        agent / "settings.json",
        {
            "extensions": [str(provider)],
            "defaultProvider": "kestrel-runtime-fixture",
            "defaultModel": "scripted",
            "quietStartup": True,
        },
    )
    actions = [
        {"name": "write", "input": {"path": target, "content": (FIXTURES / source).read_text()}}
        for source, target in (
            ("initial-splits.json", "splits.json"),
            ("splits.json", "splits.json"),
            ("summary.json", "summary.json"),
        )
    ]
    env = {
        "PATH": os.environ["PATH"],
        "PYTHONPATH": str(FIXTURES.parents[1] / "src"),
        "PYTHONDONTWRITEBYTECODE": "1",
        "COLUMNS": "140",
        "PI_CODING_AGENT_DIR": str(agent),
        "PI_CODING_AGENT_SESSION_DIR": str(out / "sessions"),
        "PI_OFFLINE": "1",
        "KESTREL_SKIP_DOTENV": "1",
        "KESTREL_FIXTURE_ACTIONS": json.dumps(actions),
    }

    def kestrel(*args, succeeds=True):
        result = subprocess.run(
            ["kestrel", "run", *map(str, args)],
            cwd=project,
            env=env,
            text=True,
            capture_output=True,
            timeout=45,
        )
        if (result.returncode == 0) != succeeds:
            raise RuntimeError(result.stderr or result.stdout)
        return result.stdout if succeeds else result.stderr

    approval = out / "approval.json"
    held_out = out / "held-out.json"
    dump(held_out, {"fixture": "Synthetic input for launch-path disclosure only."})
    approved_run = out / "approved"
    explore = out / "explore"

    def start(directory, mode, *options, succeeds=True):
        return kestrel(
            "start",
            directory,
            "--offline",
            "--mode",
            mode,
            "--prompt",
            "Replay the cohort split edits using the scripted offline provider.",
            *options,
            succeeds=succeeds,
        )

    confirmation = ("--approval", approval, "--held-out", held_out)
    error = start(out / "missing-protocol", "confirm", *confirmation, succeeds=False)
    assert "Missing project protocol" in error
    start(explore, "explore")
    start(out / "draft", "draft")
    assert (project / "splits.json").read_bytes() == (FIXTURES / "splits.json").read_bytes()
    shutil.copyfile(FIXTURES / "kestrel.verify.json", project / "kestrel.verify.json")
    error = start(out / "missing-approval", "confirm", *confirmation, succeeds=False)
    assert "Missing approval" in error
    version, _ = json.JSONDecoder().raw_decode(kestrel("status"))
    kestrel(
        "approve",
        approval,
        "--reviewed-digest",
        version["project_sha256"],
        "--by",
        "Demo scientist (simulated approval)",
    )
    start(approved_run, "confirm", *confirmation)
    manifest = project / "kestrel.verify.json"
    spec = json.loads(manifest.read_text())
    spec["protocol"]["version"] += 1
    dump(manifest, spec)
    error = start(out / "changed-protocol", "confirm", *confirmation, succeeds=False)
    assert "Protocol drift" in error
    spec["protocol"]["version"] -= 1
    spec["objective"] += " Changed objective."
    dump(manifest, spec)
    error = start(out / "changed-scope", "confirm", *confirmation, succeeds=False)
    assert "Protocol drift" in error
    assert not any(
        (out / name).exists()
        for name in (
            "missing-protocol",
            "missing-approval",
            "changed-protocol",
            "changed-scope",
        )
    )

    def entries(directory):
        return [json.loads(line) for line in (directory / "pi.jsonl").read_text().splitlines()]

    assert "kestrel.verification_project/v1" in json.dumps(entries(out / "draft"))
    confirmed = entries(approved_run)
    exploratory = entries(explore)
    assert str(held_out) in json.dumps(confirmed)
    assert str(held_out) not in json.dumps(exploratory)
    audits = [row["data"] for row in confirmed if row.get("customType") == "kestrel.audit/v1"]
    assert [item["audit"]["findings"][0]["status"] for item in audits] == ["failed", "passed"]
    assert {item["audit"]["protocol_sha256"] for item in audits} == {version["protocol_sha256"]}
    assert [item["toolCallId"] for item in audits] == ["runtime-0", "runtime-1"]
    assert [
        row["data"]["outcome"]
        for row in exploratory
        if row.get("customType") == "kestrel.monitor/v1"
    ] == ["unavailable"] * 3
    receipt = json.loads((approved_run / "run.json").read_text())
    assert receipt["approval"]["protocol"] == receipt["protocol"] == version
    assert receipt["project_drift_at_exit"] is False
    summary_write = next(
        row for row in confirmed if row.get("message", {}).get("toolCallId") == "runtime-2"
    )
    submissions = out / "linear-layout.json"
    dump(
        submissions,
        {
            "submissions": [
                {
                    "source": {
                        "session_id": confirmed[0]["id"],
                        "observation_id": summary_write["id"],
                    },
                    "measurement": "Development mean 0.17 (n=4), "
                    "confirmation mean 0.18 (n=4), dimensionless",
                }
            ]
        },
    )
    kestrel(
        "review",
        out / "linear.html",
        "--run",
        approved_run / "run.json",
        "--layout",
        submissions,
        "--label",
        "Offline scripted Pi replay · Simulated scientist approval",
    )
    kestrel(
        "review",
        out / "explore.html",
        "--run",
        explore / "run.json",
        "--label",
        "Offline scripted Pi replay · Missing manifest",
    )
    simulated_review(out, kestrel)
    print(f"Launch and audit checks passed. Open {out / 'linear.html'} or {out / 'workers.html'}.")


def simulated_review(out, kestrel):
    def trace(id, events):
        path = out / f"{id}.jsonl"
        records = [{"type": "session", "version": 3, "id": id}, *events]
        path.write_text("".join(json.dumps(record) + "\n" for record in records))
        return path

    def message(id, parent, role, text, **fields):
        return {
            "type": "message",
            "id": id,
            "parentId": parent,
            "message": {"role": role, "content": [{"type": "text", "text": text}], **fields},
        }

    def entry(session, observation):
        return {"session_id": session, "observation_id": observation}

    lead = trace(
        "lead",
        [
            message("start", None, "user", "Review the sample inventory."),
            message("dispatch", "start", "assistant", "Dispatch two inventory workers."),
            message("receive", "dispatch", "assistant", "Receive inventory.csv from worker A."),
        ],
    )
    worker = trace(
        "worker-a",
        [
            message("begin", None, "user", "Compile inventory."),
            message(
                "failed",
                "begin",
                "toolResult",
                "Inventory source unavailable.",
                toolCallId="inventory-1",
                toolName="read",
                isError=True,
            ),
            message("send", "begin", "assistant", "Send recovered inventory.csv."),
        ],
    )
    index = out / "team.json"
    dump(
        index,
        {
            "stages": [{"name": "Inventory", "sessions": ["lead", "worker-a", "worker-b"]}],
            "workers": [
                {"parent": entry("lead", "dispatch"), "child_session_id": "worker-a"},
                {"parent": entry("lead", "dispatch"), "child_session_id": "worker-b"},
            ],
            "handoffs": [
                {
                    "sender": entry("worker-a", "send"),
                    "receiver": entry("lead", "receive"),
                    "artifact": "inventory.csv",
                },
            ],
        },
    )
    kestrel(
        "review",
        out / "workers.html",
        "--session",
        lead,
        "--session",
        worker,
        "--layout",
        index,
        "--label",
        "Simulated multi-agent trace",
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    destination = args.out.resolve()
    destination.mkdir(mode=0o700)
    replay(destination)
