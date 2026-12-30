"""The local workspace service, over real campaign stores and scripted agents."""

import asyncio
import hashlib
import http.client
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

from kestrel.campaign.acp import acp_agent
from kestrel.campaign.controller import run_task
from kestrel.campaign.proposal import Permissions, ProposedTask, sandbox
from kestrel.campaign.store import Refused
from kestrel.cli import app
from kestrel.workspace.server import Server, Workspace
from tests.test_campaign import AGENT, BAD, GOOD, NEXT, Lab, draft, gated


class Client:
    def __init__(self, lab, code=None):
        self.lab = lab
        self.server = Server(Workspace(lab.store.root, code))
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()

    def send(self, method, path, body=None, **headers):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=30)
        given = {"Authorization": f"Bearer {self.server.token}"} | {
            name: value for name, value in headers.items() if value is not None}
        for name in [name for name, value in headers.items() if value is None]:
            given.pop(name)
        connection.request(method, path, None if body is None else json.dumps(body), given)
        response = connection.getresponse()
        data = response.read()
        connection.close()
        return response, data

    def get(self, path, status=200):
        response, data = self.send("GET", path)
        assert response.status == status, data
        return json.loads(data)

    def act(self, action, status=200, **fields):
        response, data = self.send("POST", "/api/act", {"action": action, **fields})
        assert response.status == status, data
        return json.loads(data)

    def until(self, check, seconds=20, name="c"):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            view = self.get(f"/api/campaigns/{name}")
            if check(view):
                return view
            time.sleep(0.05)
        raise AssertionError(view)

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.server.workspace.maps.close()


@pytest.fixture
def lab(tmp_path):
    return Lab(tmp_path)


@pytest.fixture
def client(lab):
    client = Client(lab)
    yield client
    client.close()


def states(view):
    return {task["id"].rpartition("/")[2]: task["status"] for task in view["tasks"]}


def test_run_hold_correct_and_continue(lab, client):
    lab.create(gated(lab, BAD), dict(NEXT), features=["resume"])
    client.act("run", campaign="c")
    view = client.until(lambda v: states(v)["draft"] == "held" and not v["running"])
    assert states(view)["next"] == "blocked"
    first, _ = view["tasks"]
    assert first["retryable"] and "count / verbatim: failed" in first["attempts"][0]["explanation"]
    report = client.get(f"/api/artifacts/{first['attempts'][0]['checked']['report_sha256'][7:]}")
    assert report["intact"] and json.loads(report["text"])["findings"][0]["status"] == "failed"
    client.act("retry", task="c/main/draft", resume=True, message=GOOD)
    client.until(lambda v: states(v) == {"draft": "succeeded", "next": "ready"})
    client.act("run", campaign="c")
    view = client.until(lambda v: states(v)["next"] == "succeeded")
    inputs = view["tasks"][1]["attempts"][0]["handoff"]["input_checksums"]
    assert inputs == {"quote.json": view["tasks"][0]["attempts"][1]["handoff"]["outputs"][0]
                      ["sha256"]}
    seen = view["events"][3]["seq"]
    later = client.get(f"/api/campaigns/c?after={seen}")["events"]
    assert [e["seq"] for e in later] == [e["seq"] for e in view["events"] if e["seq"] > seen]
    assert client.get("/api/files?task=c/main/draft") == inputs


def test_abandoned_work_stays_and_reopens(lab, client):
    lab.create(draft("say hi"))
    fields = {"investigation": "c/main", "by": "Reviewer", "reason": "No assay."}
    client.act("abandon", 400, **fields)
    client.act("abandon", **fields, reopen_when=" An assay exists. ")
    assert client.get("/api/campaigns/c")["investigations"][0]["abandoned"]["reopen_when"] == (
        "An assay exists.")
    client.act("abandon", 409, **fields, reopen_when="x")
    client.act("reopen", investigation="c/main", by="Reviewer", reason="It exists.")
    kinds = [e["kind"] for e in client.get("/api/campaigns/c")["events"]]
    assert kinds == ["created", "abandoned", "reopened"]


def test_a_run_outlives_the_server(lab):
    client = Client(lab)
    lab.create(draft("pause 1\nwrite a.txt x", outputs=["a.txt"]))
    client.act("run", campaign="c")
    client.until(lambda v: states(v)["draft"] == "running")
    client.close()
    client = Client(lab)
    assert client.get("/api/campaigns/c")["running"]
    client.act("run", 409, campaign="c")
    client.until(lambda v: states(v)["draft"] == "succeeded")
    client.close()


def test_concurrent_requests_start_one_run(lab, client):
    lab.create(draft("pause 0.5"))
    codes = []

    def start():
        codes.append(client.send("POST", "/api/act", {"action": "run", "campaign": "c"})[0].status)

    threads = [threading.Thread(target=start) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(codes) == [200, 409, 409, 409, 409, 409]
    client.until(lambda v: states(v)["draft"] == "succeeded")
    assert len(lab.lines("prompt")) == 1


def test_cancel_and_unknown_outcomes_need_a_person(lab, client):
    lab.create(draft("wait"), {"id": "lost", "prompt": "crash"}, max_parallel=2)
    client.act("run", campaign="c")
    client.until(lambda v: states(v) == {"draft": "running", "lost": "unknown"})
    client.act("cancel", task="c/main/draft")
    view = client.until(lambda v: states(v)["draft"] == "cancelled")
    assert not view["tasks"][1]["retryable"]
    client.act("retry", 409, task="c/main/lost")
    client.act("resolve", 400, attempt="c/main/lost#1", outcome="failed", by=" ", reason="x")
    client.act("resolve", attempt="c/main/lost#1", outcome="failed", by="Reviewer", reason="Gone.")
    assert states(client.get("/api/campaigns/c"))["lost"] == "failed"


def test_a_command_that_is_refused_reports_why(lab, client):
    lab.create(draft("stop refusal"), max_attempts=1)
    lab.run()
    client.act("retry", task="c/main/draft")
    view = client.until(lambda v: v["launches"] and v["launches"][0]["exit_code"] is not None)
    assert view["launches"][0]["refused"] and "reached 1 attempts" in view["launches"][0]["output"]


def test_create_validates_like_a_plan_file(lab, client):
    (lab.root / "w").mkdir()
    plan = {"schema_version": "kestrel.campaign/v1", "id": "c", "objective": "Test",
            "agents": {"a": {"command": ["agent"]}},
            "investigations": [{"id": "main", "objective": "Test", "tasks": [
                {"id": "t", "prompt": "x", "agent": "a", "workspace": "w/new"}]}]}
    assert client.get("/api/overview")["campaigns"] == []
    assert not lab.store.path.exists()  # Looking creates nothing.
    assert "full path" in client.act("create", 409, plan=plan, folder="w")["error"]
    broken = plan | {"agents": {}}
    assert "agents" in client.act("create", 400, plan=broken, folder=str(lab.root))["error"]
    outside = json.loads(json.dumps(plan))
    outside["investigations"][0]["tasks"][0]["workspace"] = "../elsewhere"
    error = client.act("create", 409, plan=outside, folder=str(lab.root / "w"))["error"]
    assert "outside" in error and not (lab.root / "elsewhere").exists()
    assert client.act("create", plan=plan, folder=str(lab.root)) == {"campaign": "c"}
    assert (lab.root / "w/new").is_dir()
    assert client.get("/api/overview")["campaigns"][0]["statuses"] == ["ready"]


def propose(lab, client, question, *features):
    command = [sys.executable, str(AGENT), str(lab.log), *features]
    return client.act("propose", question=question, folder=str(lab.root), command=command,
                      max_usd=1)["campaign"]


def settled(client, name, attempts=1):
    end = time.monotonic() + 20
    while time.monotonic() < end:
        view = client.get(f"/api/campaigns/{name}")
        tries = view["tasks"][0]["attempts"]
        if len(tries) == attempts and tries[-1]["ended_at"] and not view["running"]:
            return view
        time.sleep(0.05)
    raise AssertionError(view)


@pytest.mark.parametrize("features", [("resume",), ()], ids=["resumes", "new_session"])
def test_an_agent_proposes_and_a_person_revises_and_approves(lab, client, features):
    (lab.root / "work").mkdir()
    lab.root, home = lab.root / "work", lab.root
    name = propose(lab, client, "propose first", *features)
    view = settled(client, name)
    old = view["proposal"]["versions"][-1]
    assert old["plan"]["id"] == "first" and old["problem"] is None
    fit, report = old["plan"]["investigations"][0]["tasks"]
    assert fit["permissions"] == {
        "read": [str(AGENT.resolve())], "run": ["python analysis.py"], "network": []}
    assert report["permissions"] is None  # Unstated is not the same as none.
    assert client.get("/api/overview")["campaigns"][0]["proposal"]["question"] == "propose first"
    client.act("revise", campaign=name, message="propose second")
    view = settled(client, name, 2)
    new = view["proposal"]["versions"][-1]
    assert new["plan"]["id"] == "second"
    sent = [e["data"]["prompt"] for e in view["events"] if e["kind"] == "starting"][-1]
    assert (sent == "propose second") == bool(features)
    assert '"first"' in sent or features  # A new session is told what it is changing.
    error = client.act("approve", 409, campaign=name, by="R", reply_sha256=old["reply_sha256"])
    assert "Read it again" in error["error"] and len(lab.store.campaigns()) == 1
    approval = {"campaign": name, "by": "R", "reply_sha256": new["reply_sha256"]}
    assert client.act("approve", **approval) == {"campaign": "second"}
    made = client.get("/api/campaigns/second")
    assert [t["status"] for t in made["tasks"]] == ["ready", "blocked", "ready"]
    assert not any(t["attempts"] for t in made["tasks"])  # Approval starts nothing.
    assert made["events"][0]["data"]["approves"] == approval
    assert made["limits"]["max_usd"] == 2 and made["agents"] == ["agent"]
    assert "already approved" in client.act("approve", 409, **approval)["error"]
    client.act("run", campaign="second")
    assert client.get("/api/campaigns/second")["running"]  # Even before the process is ready.
    view = client.until(lambda v: all(t["status"] == "succeeded" for t in v["tasks"]),
                        name="second")
    denied = [e["data"]["title"] for e in view["events"] if e["kind"] == "permission_denied"]
    assert denied == ["Read /data/rows.csv"] * 2
    assert report["optional_outputs"] == ["figure.png"] and fit["optional_outputs"] == []
    said = {t["id"]: t["attempts"][0]["explanation"] for t in view["tasks"]}
    assert said["second/direct/report"] == "Missing: figure.png."
    assert client.get("/api/files?task=second/direct/report") == {"figure.png": None}
    # Kestrel cannot set permissions for this agent, so it sends none.
    assert "settings" not in view["events"][0]["data"]["approves"]
    assert set(lab.lines("options")) == {"options null"}
    lab.root = home


@pytest.mark.parametrize("answer, problem", [
    ("propose p {\"max_usd\": 0}", "max_usd"),
    ("propose p {\"command\": [\"rm\"]}", "command"),
    ("propose p {\"max_usd\": 0.1}", "reserves more"),
    ('propose p {"investigations": [{"id": "a", "objective": "x", "tasks": [{"id": "t", '
     '"prompt": "x", "reserve_usd": 0.1, "check": "../plan.json"}]}]}', "is not in"),
], ids=["no_limit", "own_command", "budget", "outside_check"])
def test_a_plan_that_cannot_be_created_says_why(lab, client, answer, problem):
    (lab.root / "work").mkdir()
    (lab.root / "plan.json").write_text("{}")
    lab.root = lab.root / "work"
    name = propose(lab, client, answer)
    version = settled(client, name)["proposal"]["versions"][-1]
    assert problem in version["problem"]
    client.act("approve", 400 if problem == "max_usd" else 409, campaign=name, by="R",
               reply_sha256=version["reply_sha256"]) if version["plan"] else None
    assert client.get("/api/overview")["campaigns"][0]["id"] == name
    assert len(lab.store.campaigns()) == 1


def plan_with(**permissions):
    task = {"id": "t", "prompt": "say hi", "reserve_usd": 0.5, "permissions": permissions}
    items = [{"id": "a", "objective": "x", "tasks": [task]}]
    return "propose p " + json.dumps({"investigations": items})


def test_approval_allows_only_what_the_plan_lists(lab, client):
    work = lab.root / "work"
    (work / "data").mkdir(parents=True)
    rows = work / "rows.csv"
    rows.write_text("1")
    lab.root = work
    name = propose(lab, client, plan_with(
        read=[str(rows), str(work / "data")], run=["/bin/py analysis.py"],
        network=["example.org"]), "claude")
    view = settled(client, name)["proposal"]
    assert view["grants"] is True and view["versions"][-1]["problem"] is None
    client.act("approve", campaign=name, by="R",
               reply_sha256=view["versions"][-1]["reply_sha256"])
    approval = client.get("/api/campaigns/p")["events"][0]["data"]["approves"]
    assert list(approval["settings"]) == ["a/t"]
    limits = approval["settings"]["a/t"]["sandbox"]
    assert limits["enabled"] and limits["failIfUnavailable"]
    assert not limits["allowUnsandboxedCommands"] and not limits["autoAllowBashIfSandboxed"]
    assert limits["network"] == {"allowedDomains": ["example.org"]}
    shown = view["versions"][-1]["sandboxes"]["a/t"]  # A person read the same limits.
    assert limits["filesystem"] == {
        "denyRead": shown["hidden"], "allowRead": shown["read"] + shown["programs"]}
    assert {str(Path.home()), str(work), str(lab.store.root)} <= set(shown["hidden"])
    assert {str(rows), str(work / "data"), str(work / "p/a/t")} <= set(shown["read"])
    assert str(work) not in shown["read"]
    rules = approval["settings"]["a/t"]["permissions"]
    real = work.resolve()
    assert set(rules["allow"]) == {
        "Read(./**)", "Write(./**)", "Edit(./**)", "Bash(/bin/py analysis.py)",
        "WebFetch(domain:example.org)", f"Read(/{rows})", f"Read(/{work}/data/**)",
        f"Read(/{real}/rows.csv)", f"Read(/{real}/data/**)"}
    assert set(rules["deny"]) == {
        "Write(./.claude/**)", "Edit(./.claude/**)", "WebSearch", "Agent"}


def test_a_task_is_told_the_exact_commands_that_were_approved(lab, client):
    (lab.root / "work").mkdir()
    lab.root = lab.root / "work"
    name = propose(lab, client, plan_with(run=["/bin/sh a.sh .", "/bin/sh b.sh"]), "claude")
    version = settled(client, name)["proposal"]["versions"][-1]
    client.act("approve", campaign=name, by="R", reply_sha256=version["reply_sha256"])
    with lab.store.transaction() as db:
        db.execute("UPDATE tasks SET prompt = 'error no' WHERE id = 'p/a/t'")
    asyncio.run(run_task(lab.store, "p/a/t", acp_agent))
    asyncio.run(run_task(lab.store, "p/a/t", acp_agent, retry=True, message="say again"))
    sent = [e["data"]["prompt"] for e in lab.store.events("p") if e["kind"] == "starting"]
    assert len(sent) == 2 and sent[1].startswith("error no\n\nsay again\n")
    for prompt in sent:
        assert "\n/bin/sh a.sh .\n/bin/sh b.sh\n" in prompt
        assert "not a decision by the scientist" in prompt


def test_a_task_without_commands_is_told_so(lab, client):
    approved(lab, client)
    asyncio.run(run_task(lab.store, "p/a/t", acp_agent))
    prompt = next(e["data"]["prompt"] for e in lab.store.events("p") if e["kind"] == "starting")
    assert "approved no commands" in prompt


def limits(run, work, store):
    task = ProposedTask(id="t", prompt="x", reserve_usd=1, permissions=Permissions(run=[run]))
    return sandbox(task, work, (work.parent, store))


def test_a_command_can_read_the_python_that_it_runs_and_no_more_of_the_home_folder(
    tmp_path, monkeypatch
):
    home = tmp_path.resolve() / "home"
    monkeypatch.setenv("HOME", str(home))
    base, env, tools = home / "pythons/3.12", home / "study/.venv", home / "bin"
    for folder in (base / "lib/python3.12", base / "bin", env / "bin", tools, home / "lib/python3"):
        folder.mkdir(parents=True)
    for program in (base / "bin/python3.12", tools / "plain"):
        program.write_text("#!/bin/sh\n")
        program.chmod(0o755)
    (env / "bin/python").symlink_to(base / "bin/python3.12")
    (env / "pyvenv.cfg").write_text(f"home = {base}/bin\nversion = 3.12\n")

    def programs(command):
        return limits(command, home / "work/t", home / "store")["programs"]

    python = base / "bin/python3.12"
    assert programs(f"{env}/bin/python a.py") == sorted(
        map(str, [env, env / "bin/python", base, python]))
    # Its folder is the home folder itself, which stays hidden.
    assert programs(f"{tools}/plain x") == [str(tools / "plain")]
    assert programs("/bin/sh a.sh") == programs("./own.sh") == programs("no-such-program") == []


def test_a_folder_that_reads_as_a_wildcard_cannot_be_sandboxed(tmp_path):
    with pytest.raises(ValueError, match="as a wildcard"):
        limits("/bin/sh a.sh", tmp_path / "study [1]/t", tmp_path / "store")


def test_unstated_permissions_allow_only_the_task_folder(lab, client):
    (lab.root / "work").mkdir()
    lab.root = lab.root / "work"
    name = propose(lab, client, "propose p", "claude")
    version = settled(client, name)["proposal"]["versions"][-1]
    client.act("approve", campaign=name, by="R", reply_sha256=version["reply_sha256"])
    approval = client.get("/api/campaigns/p")["events"][0]["data"]["approves"]
    rules = approval["settings"]["direct/report"]
    assert rules["permissions"]["allow"] == ["Read(./**)", "Write(./**)", "Edit(./**)"]
    assert "WebFetch" in rules["permissions"]["deny"]
    assert rules["permissions"]["defaultMode"] == "default"  # Ask, so that Kestrel can deny.


def test_a_plan_chooses_among_the_models_that_the_agent_offers(lab, client):
    (lab.root / "work").mkdir()
    lab.root = lab.root / "work"
    task = {"id": "t", "prompt": "say hi", "reserve_usd": 0.5}

    def answer(model):
        items = [{"id": "a", "objective": "x", "tasks": [{**task, "model": model}]}]
        return "propose p " + json.dumps({"investigations": items})

    name = propose(lab, client, answer("huge"), "models", "resume")
    version = settled(client, name)["proposal"]["versions"][-1]
    assert "names the model huge" in version["problem"]
    assert lab.lines("told of models")
    assert (version["model"], version["models"][2]["value"]) == ("default", "small")
    client.act("revise", campaign=name, message=answer("small"))
    version = settled(client, name, 2)["proposal"]["versions"][-1]
    assert version["problem"] is None
    client.act("approve", campaign=name, by="R", reply_sha256=version["reply_sha256"])
    client.act("run", campaign="p")
    view = client.until(lambda v: v["tasks"][0]["status"] == "succeeded", name="p")
    assert view["tasks"][0]["model"] == "small" and lab.lines("set") == ["set m small"]


def approved(lab, client, *features):
    """Approve a plan of one task, p/a/t, that says hi."""
    (lab.root / "work").mkdir(exist_ok=True)
    lab.root = lab.root / "work"
    name = propose(lab, client, plan_with(), "claude", "models", *features)
    version = settled(client, name)["proposal"]["versions"][-1]
    client.act("approve", campaign=name, by="R", reply_sha256=version["reply_sha256"])


def test_claude_code_plans_without_tools_that_act(lab, client):
    (lab.root / "work").mkdir()
    lab.root = lab.root / "work"
    name = propose(lab, client, "say Which assay?", "claude", "models", "resume")
    settled(client, name)
    client.act("revise", campaign=name, message="say more")
    settled(client, name, 2)
    given = [json.loads(line.partition(" ")[2]) for line in lab.lines("options")]
    assert [g["options"]["tools"] for g in given] == [["Read", "Glob", "Grep"]] * 2
    assert all(g["options"]["strictMcpConfig"] for g in given)  # Nor may connected services act.
    assert lab.lines("set") == ["set p default"] * 2
    sessions = [e["data"] for e in lab.store.events(name) if e["kind"] == "session"]
    assert [s["permission_mode"] for s in sessions] == ["default"] * 2
    assert list(lab.root.iterdir()) == []


@pytest.mark.parametrize("feature", ["no-default", "keeps-mode"])
def test_planning_costs_nothing_if_claude_code_would_not_ask(lab, client, feature):
    (lab.root / "work").mkdir()
    lab.root = lab.root / "work"
    name = propose(lab, client, "write a.txt x", "claude", "models", feature)
    attempt = settled(client, name)["tasks"][0]["attempts"][0]
    assert attempt["state"] == "failed" and "ask before it acts" in attempt["explanation"]
    assert lab.lines("prompt") == [] and list(lab.root.iterdir()) == []


def test_an_approved_task_starts_only_in_a_mode_that_asks(lab, client):
    approved(lab, client)
    before = len(lab.lines("set"))
    assert asyncio.run(run_task(lab.store, "p/a/t", acp_agent))[1] == "succeeded"
    assert lab.lines("set")[before:] == ["set p default"]
    # Only planning loses the tools that act.
    assert "tools" not in json.loads(lab.lines("options")[-1].partition(" ")[2])["options"]


def test_an_approved_task_does_not_start_if_claude_code_keeps_its_mode(lab, client):
    approved(lab, client)
    with lab.store.transaction() as db:  # The agent as it would be after its settings changed.
        spec = json.loads(db.execute("SELECT agents FROM campaigns WHERE id = 'p'").fetchone()[0])
        spec["agent"]["command"].append("keeps-mode")
        db.execute("UPDATE campaigns SET agents = ? WHERE id = 'p'", (json.dumps(spec),))
    before = len(lab.lines("prompt"))
    _, state, reason = asyncio.run(run_task(lab.store, "p/a/t", acp_agent))
    assert state == "failed" and "ask before it acts" in reason
    assert len(lab.lines("prompt")) == before


def test_permissions_come_from_the_approval_and_not_from_the_folder(lab, client):
    approved(lab, client, "resume")
    folder = lab.root / "p/a/t"
    assert list(folder.iterdir()) == []
    allowed = client.get("/api/campaigns/p")["events"][0]["data"]["approves"]["settings"]["a/t"]
    own = folder / ".claude/settings.local.json"
    own.parent.mkdir()
    own.write_text('{"permissions": {"allow": ["Bash"]}}')
    with lab.store.transaction() as db:
        db.execute("UPDATE tasks SET prompt = 'error no' WHERE id = 'p/a/t'")
    asyncio.run(run_task(lab.store, "p/a/t", acp_agent))
    asyncio.run(run_task(lab.store, "p/a/t", acp_agent, retry=True, resume=True))
    given = [json.loads(line.partition(" ")[2]) for line in lab.lines("options")][-2:]
    assert given == [{"options": {"settingSources": ["user"], "settings": allowed}}] * 2


def test_a_campaign_approved_when_settings_were_files_still_starts_with_them(lab, client):
    approved(lab, client)
    own = lab.root / "p/a/t/.claude/settings.local.json"
    own.parent.mkdir()
    written = '{"permissions": {"allow": ["Read(./**)"]}}'
    digest = "sha256:" + hashlib.sha256(written.encode()).hexdigest()
    with lab.store.transaction() as db:
        db.execute("UPDATE events SET data = ? WHERE campaign_id = 'p' AND kind = 'created'",
                   (json.dumps({"approves": {"granted": {"a/t": digest}}}),))
    own.write_text('{"permissions": {"allow": ["Bash"]}}')
    with pytest.raises(Refused, match="changed after the plan was approved"):
        asyncio.run(run_task(lab.store, "p/a/t", acp_agent))
    own.write_text(written)
    assert asyncio.run(run_task(lab.store, "p/a/t", acp_agent))[1] == "succeeded"
    given = json.loads(lab.lines("options")[-1].partition(" ")[2])["options"]
    assert given["settings"] == json.loads(written)


@pytest.mark.parametrize("asked", [
    {"read": ["rows.csv"]}, {"read": ["/no/such/file"]}, {"read": ["/etc/*"]}, {"read": ["/"]},
    {"read": ["WORK"]}, {"read": ["STORE"]}, {"run": ["python *"]}, {"run": ["a && b"]},
    {"run": ["a) , Bash(*"]}, {"run": [" "]}, {"run": ["python 'a.py"]}, {"network": ["*.org"]},
    {"network": ["https://example.org"]}, {"run": ["python a.py\u202e yp.b"]},
    {"run": ["python\ta.py"]}, {"read": ["/etc/hosts\u200b"]},
], ids=lambda asked: json.dumps(asked))
def test_vague_or_private_permissions_cannot_be_approved(lab, client, asked):
    (lab.root / "work").mkdir()
    store, lab.root = lab.store.root, lab.root / "work"
    names = {"WORK": str(lab.root), "STORE": str(store)}
    asked = {key: [names.get(x, x) for x in value] for key, value in asked.items()}
    name = propose(lab, client, plan_with(**asked), "claude")
    version = settled(client, name)["proposal"]["versions"][-1]
    assert "Task t asks to" in version["problem"]
    client.act("approve", 409, campaign=name, by="R", reply_sha256=version["reply_sha256"])
    assert "p" not in lab.store.campaigns()


def test_a_question_is_not_a_plan_and_a_rejection_is_kept(lab, client):
    (lab.root / "work").mkdir()
    lab.root = lab.root / "work"
    name = propose(lab, client, "say Which assay?")
    assert settled(client, name)["proposal"]["versions"] == []
    client.act("reject", 400, campaign=name, by="R", reason=" ")
    client.act("reject", campaign=name, by="R", reason="Wrong question.")
    decision = client.get(f"/api/campaigns/{name}")["proposal"]["decision"]
    assert (decision["outcome"], decision["reason"]) == ("rejected", "Wrong question.")
    client.act("revise", campaign=name, message="say more")
    client.until(lambda v: v["launches"][-1]["refused"], name=name)
    assert len(lab.lines("prompt")) == 1


@pytest.mark.parametrize("headers", [
    {"Authorization": None}, {"Authorization": "Bearer wrong"}, {"Host": "example.com"},
], ids=["no_token", "wrong_token", "rebound_name"])
def test_requests_without_the_token_or_from_another_name_are_refused(lab, client, headers):
    lab.create(draft("say hi"))
    for method, path, body in (("GET", "/api/campaigns/c", None),
                               ("POST", "/api/act", {"action": "run", "campaign": "c"})):
        response, data = client.send(method, path, body, **headers)
        assert response.status == 403 and b"draft" not in data
    assert states(client.get("/api/campaigns/c")) == {"draft": "ready"}


def test_only_recorded_things_can_be_read(lab, client):
    lab.create(draft("write a.txt x", outputs=["a.txt"]))
    lab.run()
    assert client.server.server_address[0] == "127.0.0.1"
    for path in ("/api/artifacts/..%2F..%2Fplan.yaml", "/api/artifacts/" + "0" * 64,
                 "/api/log?attempt=../../plan.yaml", "/api/files?task=/etc",
                 "/../server.py", "/engine.js", "/api/nothing"):
        client.get(path, 404)
    response, _ = client.send("POST", "/api/code", {"task": "", "method": "project", "args": [""]})
    assert response.status == 404
    page, body = client.send("GET", "/", Authorization=None)
    assert page.status == 200 and client.server.token.encode() not in body
    assert "script-src 'self'" in page.getheader("Content-Security-Policy")
    digest = lab.task()["attempts"][0]["handoff"]["outputs"][0]["sha256"]
    lab.store.artifact(digest).write_text("changed")
    assert client.get(f"/api/artifacts/{digest[7:]}")["intact"] is False


@pytest.mark.skipif(shutil.which("node") is None, reason="requires Node.js")
def test_code_map_reads_a_workspace_and_follows_edits(lab, client):
    lab.create(draft("say hi"))
    source = lab.root / "draft/fit.py"
    source.write_text("def fit(rows):\n    return sum(rows)\n")

    def ask(method, *args):
        response, data = client.send(
            "POST", "/api/code", {"task": "c/main/draft", "method": method, "args": args})
        return response.status, json.loads(data)

    status, project = ask("project", "")
    assert status == 200 and [f["id"] for f in project["files"]] == ["fit.py"]
    assert ask("close")[0] == 409
    before = ask("version")[1]
    for _ in range(100):  # The watcher may start after the first answer.
        source.write_text(source.read_text() + "\n")
        (lab.root / "draft/more.py").write_text("x = 1\n")
        time.sleep(0.25)
        if ask("version")[1] != before:
            break
    assert {f["id"] for f in ask("project", "")[1]["files"]} == {"fit.py", "more.py"}


def test_command_prints_a_working_link_and_refuses_agents(lab, monkeypatch):
    lab.create(draft("say hi"))
    command = [sys.executable, "-m", "kestrel", "workspace", "--store", str(lab.store.root),
               "--no-open"]
    process = subprocess.Popen(command, stdout=subprocess.PIPE, text=True,
                               env=os.environ | {"PYTHONUNBUFFERED": "1"},
                               # A shell's background jobs ignore Ctrl-C, and children inherit that.
                               preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))
    try:
        port, token = re.search(r"127\.0\.0\.1:(\d+)/#token=(\S+)",
                                process.stdout.readline()).groups()
        connection = http.client.HTTPConnection("127.0.0.1", int(port), timeout=10)
        connection.request("GET", "/api/overview", headers={"Authorization": f"Bearer {token}"})
        assert json.loads(connection.getresponse().read())["campaigns"][0]["id"] == "c"
        connection.close()
    finally:
        process.send_signal(signal.SIGINT)
        assert process.wait(10) == 0
        process.stdout.close()
    monkeypatch.setenv("KESTREL_AGENT_SESSION", "1")
    refused = CliRunner().invoke(app, ["workspace", "--no-open"])
    assert refused.exit_code == 2 and "agent session" in refused.output


def test_built_assets_ship_with_the_package():
    assets = Path(sys.modules["kestrel.workspace.server"].ASSETS)
    for name in ("index.html", "app.js", "app.css", "engine.js", "web-tree-sitter.wasm",
                 "tree-sitter-python.wasm", "THIRD-PARTY-LICENSES.txt"):
        assert (assets / name).stat().st_size
