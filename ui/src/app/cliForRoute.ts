import {
  artifactCli,
  docCli,
  runCli,
  runsListCli,
  variantsCli,
  workspaceHomeCli,
  type CliHint,
} from '@/data';
import type { Route } from './routing';

/** Every view has a CLI/file equivalent; shown in the context panel. */
export function cliForRoute(route: Route): CliHint[] {
  switch (route.name) {
    case 'runs':
      return runsListCli();
    case 'run':
      return runCli(route.runId);
    case 'artifact':
      return artifactCli(route.runId, route.caseId, route.designer);
    case 'ws':
      return workspaceHomeCli();
    case 'ws_variants':
      return variantsCli(route.path);
    case 'ws_doc':
    case 'ws_diff':
      return docCli(route.path, 'other');
    case 'ws_launch':
      return launchCli(route.suite);
    case 'ws_job':
      return jobCli(route.runId);
    case 'usage':
    case 'usage_run':
    case 'not_found':
      return [];
  }
}

function launchCli(suite: string): CliHint[] {
  return [
    {
      label: 'Offline run (no paid API)',
      command: `kestrel bench run --suite ~/kestrel-workspace/suites/${suite} --runs-dir ~/kestrel-workspace/runs --run-id <id>`,
    },
    { label: 'List designers and availability', command: 'kestrel designers list' },
  ];
}

function jobCli(runId: string): CliHint[] {
  return [
    { label: 'Status file', command: `cat ~/kestrel-workspace/runs/${runId}/status.json` },
    { label: 'Log', command: `tail -f ~/kestrel-workspace/runs/${runId}/job.log` },
    {
      label: 'Inspect the finished run',
      command: `kestrel inspect ~/kestrel-workspace/runs/${runId}`,
    },
  ];
}
