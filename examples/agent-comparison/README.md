# Compare agents on your own research tasks

Give your setup agent this request.

> Set up a Kestrel experiment to compare Claude Code, Codex, and Antigravity on my tasks in `research-tasks/`. Draft one task prompt and one Kestrel verification manifest per scenario. Put only provider-approved inputs in the run workspaces. Use the same prompt, inputs, and protocol for advisory, record-only, and agent-alone runs. Ask me for independent acceptance criteria and any missing reference data. Create a separate final machine scorer, show me exactly what it tests, and leave scientific acceptance pending for my review. Before launch, show me the protocol fingerprints, models, permission settings, run count, time limits, and budget. Wait for me to approve those and sign in to the CLIs. Then launch fresh workspaces with the Kestrel agent comparison recipe, keep incomplete runs in the results, and give me the offline dashboard and CSV.

The setup agent can stage a definition, draft manifests and final scorers, launch the reviewed matrix, capture supported native traces, and render the dashboard. The scientist approves data sharing and the frozen manifests, provides or approves independent references and scorers, selects model access and budget, and signs into each provider CLI. Scientific acceptance requires review of the delivered research and, where applicable, execution of its reproduction script.

## Define and launch

Install Kestrel from this checkout in an environment with Python 3.11 or newer. Run from the checkout root. The recipe accepts the same Python interpreter that has Kestrel installed.

```sh
python -m pip install -e .
python examples/agent-comparison/experiment.py launch experiment.json private/run-001 review/run-001
```

The two output directories must be fresh. Open `review/run-001/index.html` offline. The private directory retains workspaces, CLI output, copied native traces and results. The export contains normalized research evidence and should be reviewed before sharing.

Create `experiment.json` using this shape. Paths are relative to its directory. Remove agents you do not intend to run.

```json
{
  "title": "Research task comparison",
  "approved_by": "Scientist who reviewed the manifests",
  "scenarios": [{
    "id": "example",
    "title": "Example research task",
    "task": "cases/example/task.md",
    "inputs": "cases/example/inputs",
    "scorer": "cases/example/score.py",
    "reviewed_digest": "<SHA-256 of the approved inputs/kestrel.verify.json>"
  }],
  "agents": {
    "claude": {"executable": "claude", "model": "sonnet", "timeout_seconds": 180, "max_budget_usd": 0.45},
    "codex": {"executable": "codex", "timeout_seconds": 180},
    "antigravity": {"executable": "agy", "timeout_seconds": 300}
  },
  "arms": ["advisory", "record-only", "alone"],
  "repeats": 1,
  "parallel": 1
}
```

- Put `kestrel.verify.json` and its workspace inputs in each `inputs` directory. Compute its exact file hash with `shasum -a 256 cases/example/inputs/kestrel.verify.json` after review. The launcher checks that hash and records a Kestrel approval receipt bound to each staged instrumented workspace. Keep the scorer and any final-only reference outside the staged inputs directory. A verifier with reference evidence inside the workspace exposes those files to the harness. Keep provider access settings and evaluation blinding consistent with the study design.
- The reviewed Python scorer receives the run workspace as its only argument. Return 0 for pass, 1 for fail, or another code when scoring cannot be completed. The same scorer runs for all arms. Expected audit coverage comes from required subject and requirement pairs in the frozen manifest. A check needs a supported native write to a scoped output to produce live audit evidence.
- Claude Code uses project-local hooks and an optional Claude budget. Codex uses project-local hook trust for the invocation. Antigravity uses sandboxed auto mode and project-local receipts. The pilot used Claude Code 2.1.321, Codex 0.178.0-alpha.5, and Antigravity CLI 1.6.0. Use a signed-in profile free of unrelated hooks and review the harness permissions before use. An optional `allowed_command` lets Claude Code request an exact shell command and sets an allow rule for Antigravity. Configure Codex and Antigravity budgets through the provider or account.
- The launcher records runner wall time, including hook overhead. Claude CLI dollar totals are labeled estimates. Real billed amounts can be imported with a JSON mapping from run ID to `{"amount":0.12,"currency":"USD","kind":"measured","source":"Provider billing export","comparison_group":"regulated-api-billing"}`. Use the same comparison group only for values with genuinely comparable coverage and billing basis. Export again with `python examples/agent-comparison/experiment.py review private/run-001 review/run-001-with-costs --costs billing.json`.
- Advisory and record-only target the same eligible native writes. Agent-alone runs use the same task and manifest with Kestrel live hooks disabled. One selected run per matrix cell can demonstrate coverage and delivery. Effects on accuracy or efficiency require repeated matched runs and independent scientific acceptance.

Use separate directories for repeat launches. The same definition can also request more than one independent run per cell through `repeats`.
