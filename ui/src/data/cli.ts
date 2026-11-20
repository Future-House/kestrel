/**
 * CLI/Python equivalents for every view: the UI must never be the only way to see something.
 * Commands verified against `kestrel --help` at the time of writing.
 */
export const RUNS_DIR = 'runs';

export interface CliHint {
  label: string;
  command: string;
}

export function runsListCli(): CliHint[] {
  return [
    { label: 'List run directories', command: `ls ${RUNS_DIR}` },
    {
      label: 'Create a demo run',
      command: `kestrel bench run --suite examples/design_bench --run-id ui-demo --runs-dir ${RUNS_DIR}`,
    },
  ];
}

export function runCli(runId: string): CliHint[] {
  return [
    { label: 'Validate and summarize', command: `kestrel inspect ${RUNS_DIR}/${runId}` },
    { label: 'Read the report', command: `cat ${RUNS_DIR}/${runId}/report.md` },
    { label: 'Raw results', command: `cat ${RUNS_DIR}/${runId}/run.json` },
  ];
}

export function artifactCli(runId: string, caseId: string, designer: string): CliHint[] {
  const p = `${RUNS_DIR}/${runId}/artifacts/${caseId}/${designer}.json`;
  return [
    { label: 'Validate and summarize', command: `kestrel inspect ${p}` },
    { label: 'Schema', command: 'kestrel schema artifact' },
  ];
}

// ---------------------------------------------------------------- workspace views
export const WORKSPACE_DIR = '~/kestrel-workspace';

export function workspaceHomeCli(): CliHint[] {
  return [
    { label: 'Create a workspace', command: `kestrel workspace init ${WORKSPACE_DIR}` },
    {
      label: 'Copy a fixture suite in (copy-on-edit)',
      command: `kestrel workspace new-suite --from src/kestrel/examples/design_bench --workspace ${WORKSPACE_DIR}`,
    },
    {
      label: 'List suites, cases, variant sets',
      command: `kestrel workspace list ${WORKSPACE_DIR}`,
    },
    {
      label: 'Set who you are (stamped on approvals)',
      command: 'kestrel config set actor expert:<handle>',
    },
    {
      label: 'Serve with panel writes',
      command: `kestrel serve --workspace ${WORKSPACE_DIR} --allow-writes`,
    },
  ];
}

export function variantsCli(path: string): CliHint[] {
  const f = `${WORKSPACE_DIR}/${path}`;
  return [
    { label: 'Show (validated)', command: `kestrel variants show ${f}` },
    {
      label: 'Show what designers may see (held-out hidden)',
      command: `kestrel variants show ${f} --design-view`,
    },
    {
      label: 'Edit split / effect / targets',
      command: `kestrel variants edit ${f} --id <variant-id> --split dev --by expert:<handle>`,
    },
    {
      label: 'Approve',
      command: `kestrel variants approve ${f} --id <variant-id> --by expert:<handle>`,
    },
    {
      label: 'Reject',
      command: `kestrel variants reject ${f} --id <variant-id> --by expert:<handle>`,
    },
    { label: 'Log hand edits', command: `kestrel variants review ${f} --by expert:<handle>` },
    {
      label: 'Propose from the AgentSpec (no model)',
      command: `kestrel variants propose --suite ${WORKSPACE_DIR}/suites/<suite> --out ${f}`,
    },
  ];
}

export function docCli(path: string, kind: string): CliHint[] {
  const f = `${WORKSPACE_DIR}/${path}`;
  const hints: CliHint[] = [{ label: 'Read the file', command: `cat ${f}` }];
  if (kind === 'request' || kind === 'variant_set') {
    hints.unshift({ label: 'Validate and summarize', command: `kestrel inspect ${f}` });
  }
  if (kind === 'agent_spec')
    hints.push({ label: 'AgentSpec JSON Schema', command: 'kestrel schema agent-spec' });
  return hints;
}

export function chatCli(): CliHint[] {
  return [
    { label: 'Chat protocol (JSON Schema)', command: 'kestrel schema chat-events' },
    {
      label: 'Replay engine, offline',
      command: `kestrel serve --workspace ${WORKSPACE_DIR} --allow-writes --chat replay`,
    },
  ];
}
