import { useState } from 'react';
import { Label } from '@feathers/components/label';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@feathers/components/select';
import {
  Table,
  TableBody,
  TableCaption,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@feathers/components/table';
import { Tooltip, TooltipContent, TooltipTrigger } from '@feathers/components/tooltip';
import { OutcomeBadge, SplitBadge } from '@/components/Badges';
import { CiAxis, CiPlot } from '@/components/CiPlot';
import { EmptyState, Mono, Section } from '@/components/Layout';
import { StatusChip } from '@/components/StatusChip';
import {
  caseRows,
  ciDomain,
  controlSummary,
  detectionPairs,
  DIRECTION_LABEL,
  filterDetections,
  fmtCi,
  fmtEffect,
  fmtMean,
  fmtP,
  OUTCOME_LABEL,
  outcomeCounts,
  VARIANT_KIND_LABEL,
  type Run,
  type SplitFilter,
  type VariantDetection,
  type VariantOutcome,
} from '@/data';
import { CasePicker, SplitPicker } from './MetricsTab';

function Num({ v, fmt }: { v: number | null; fmt: (n: number) => string }) {
  return v === null ? (
    <span className="text-muted-foreground">—</span>
  ) : (
    <span className="font-mono tabular-nums">{fmt(v)}</span>
  );
}

export function DetectionTable({
  dets,
  descriptions,
}: {
  dets: VariantDetection[];
  descriptions: Record<string, string>;
}) {
  const domain = ciDomain(dets);
  return (
    <Table aria-label="Variant detection">
      <TableCaption>
        Effect = variant mean − reference mean over paired graded tasks; 95% CI is a paired
        bootstrap; p is a two-sided sign-flip test. Shaded band: ±threshold.
      </TableCaption>
      <TableHeader>
        <TableRow>
          <TableHead>Variant</TableHead>
          <TableHead>Kind</TableHead>
          <TableHead>Variant split</TableHead>
          <TableHead>Expected</TableHead>
          <TableHead>Relevant</TableHead>
          <TableHead className="text-right">n</TableHead>
          <TableHead className="text-right">Ref</TableHead>
          <TableHead className="text-right">Variant</TableHead>
          <TableHead className="text-right">Effect</TableHead>
          <TableHead>95% CI</TableHead>
          <TableHead>
            <span className="sr-only">CI plot</span>
            <CiAxis domain={domain} />
          </TableHead>
          <TableHead className="text-right">p</TableHead>
          <TableHead>Outcome</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {dets.map(d => (
          <TableRow key={d.variant_id} data-outcome={d.outcome}>
            <TableCell className="max-w-72 min-w-52 whitespace-normal">
              <Tooltip>
                <TooltipTrigger asChild>
                  <button
                    type="button"
                    className="text-left font-mono text-xs break-all underline decoration-dotted underline-offset-2"
                  >
                    {d.variant_id}
                  </button>
                </TooltipTrigger>
                <TooltipContent className="max-w-sm">
                  {descriptions[d.variant_id] ?? 'No description in run.json'}
                </TooltipContent>
              </Tooltip>
              {d.error ? <p className="text-xs text-k-bad">{d.error}</p> : null}
            </TableCell>
            <TableCell>{VARIANT_KIND_LABEL[d.kind]}</TableCell>
            <TableCell>
              <SplitBadge split={d.split} what="variant" />
            </TableCell>
            <TableCell className="text-sm whitespace-normal">
              {DIRECTION_LABEL[d.expected_direction]}
              {d.expected_capability ? (
                <span className="text-muted-foreground"> / {d.expected_capability}</span>
              ) : null}
            </TableCell>
            <TableCell>
              {d.relevant ? 'yes' : <span className="text-muted-foreground">no</span>}
            </TableCell>
            <TableCell className="text-right tabular-nums">{d.n_paired_tasks}</TableCell>
            <TableCell className="text-right">
              <Num v={d.reference_mean} fmt={fmtMean} />
            </TableCell>
            <TableCell className="text-right">
              <Num v={d.variant_mean} fmt={fmtMean} />
            </TableCell>
            <TableCell className="text-right font-semibold">
              <Num v={d.effect} fmt={fmtEffect} />
            </TableCell>
            <TableCell>
              {d.ci95 ? (
                <span className="font-mono text-xs tabular-nums">{fmtCi(d.ci95)}</span>
              ) : (
                <StatusChip tone="neutral" label="no CI" />
              )}
            </TableCell>
            <TableCell>
              <CiPlot effect={d.effect} ci={d.ci95} threshold={d.threshold} domain={domain} />
            </TableCell>
            <TableCell className="text-right">
              <Num v={d.p_value} fmt={fmtP} />
            </TableCell>
            <TableCell>
              <OutcomeBadge outcome={d.outcome} />
            </TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}

export function ControlsSummary({ dets }: { dets: VariantDetection[] }) {
  const { controls, falseAlarms, withData } = controlSummary(dets);
  if (controls.length === 0) {
    return (
      <EmptyState>
        No neutral controls in this selection: false alarms cannot be assessed.
      </EmptyState>
    );
  }
  return (
    <div className="space-y-2 text-sm">
      <p>
        <strong>
          {falseAlarms} false alarm{falseAlarms === 1 ? '' : 's'}
        </strong>{' '}
        among {withData} control{withData === 1 ? '' : 's'} with data
        {controls.length > withData ? ` (${controls.length - withData} without data)` : ''}. A
        control (expected: no change) raises a false alarm when |effect| ≥ threshold.
      </p>
      <ul className="flex flex-wrap gap-2">
        {controls.map(c => (
          <li key={c.variant_id} className="flex items-center gap-1">
            <Mono>{c.variant_id}</Mono> <OutcomeBadge outcome={c.outcome} />
          </li>
        ))}
      </ul>
    </div>
  );
}

function OutcomeTally({ dets }: { dets: VariantDetection[] }) {
  const counts = outcomeCounts(dets);
  return (
    <ul className="flex flex-wrap gap-2" aria-label="Outcome counts">
      {(Object.entries(counts) as [VariantOutcome, number][]).map(([o, n]) => (
        <li key={o}>
          <OutcomeBadge outcome={o} /> <span className="text-sm tabular-nums">×{n}</span>
          <span className="sr-only"> {OUTCOME_LABEL[o]}</span>
        </li>
      ))}
    </ul>
  );
}

export function VariantsTab({ run }: { run: Run }) {
  const pairs = detectionPairs(run);
  const cases = caseRows(run);
  const firstCase = pairs[0]?.case_id ?? cases[0]?.case_id ?? '';
  const [caseId, setCaseId] = useState(firstCase);
  const designersHere = pairs.filter(p => p.case_id === caseId).map(p => p.designer);
  const [designerChoice, setDesigner] = useState(designersHere[0] ?? '');
  const designer = designersHere.includes(designerChoice)
    ? designerChoice
    : (designersHere[0] ?? '');
  const [split, setSplit] = useState<SplitFilter>('all');
  const [relevantOnly, setRelevantOnly] = useState(false);

  const all = run.detections[caseId]?.[designer] ?? [];
  const dets = filterDetections(all, { split, relevantOnly });
  const descriptions = Object.fromEntries(run.suite.variants.map(v => [v.id, v.description]));
  const caseInfo = cases.find(c => c.case_id === caseId);
  const notRun = run.outcomes.filter(o => o.case_id === caseId && o.status !== 'supported');

  if (pairs.length === 0) {
    return (
      <EmptyState>
        No variant detections in this run (
        {run.config.run_variants
          ? 'no designer produced a runnable artifact'
          : 'variants were disabled with --no-variants'}
        ).
      </EmptyState>
    );
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end gap-4">
        <CasePicker run={run} value={caseId} onChange={setCaseId} id="variants-case" />
        <div className="flex items-center gap-2">
          <Label htmlFor="variants-designer">Designer</Label>
          <Select value={designer} onValueChange={setDesigner}>
            <SelectTrigger id="variants-designer" className="min-w-56">
              <SelectValue placeholder="No designer with detections" />
            </SelectTrigger>
            <SelectContent>
              {designersHere.map(d => (
                <SelectItem key={d} value={d}>
                  {d}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        <SplitPicker value={split} onChange={setSplit} label="Variant split" />
        <div className="flex items-center gap-2">
          <input
            id="variants-relevant"
            type="checkbox"
            checked={relevantOnly}
            onChange={e => setRelevantOnly(e.target.checked)}
            className="size-4"
          />
          <Label htmlFor="variants-relevant">Relevant to this case only</Label>
        </div>
      </div>
      <p className="flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
        Case {caseInfo ? <SplitBadge split={caseInfo.split} what="case" /> : null}
        <span>
          Threshold |effect| ≥ {run.suite.detection_threshold}, pre-declared in the suite. Reference
          mean score:{' '}
          {all[0]?.reference_mean !== null && all[0]?.reference_mean !== undefined
            ? fmtMean(all[0].reference_mean)
            : '—'}
          .
        </span>
      </p>
      {notRun.length > 0 ? (
        <p className="text-xs text-muted-foreground">
          No detections for {notRun.map(o => o.designer).join(', ')} on this case (status:{' '}
          {[...new Set(notRun.map(o => o.status))].join('/')}; see Overview for reasons).
        </p>
      ) : null}
      <Section
        title={`Variants on ${caseId} / ${designer || 'no designer'}`}
        id="variant-table"
        description={<OutcomeTally dets={dets} />}
      >
        {dets.length ? (
          <DetectionTable dets={dets} descriptions={descriptions} />
        ) : (
          <EmptyState>No variants match the filters.</EmptyState>
        )}
      </Section>
      <Section
        title="Neutral controls"
        id="controls"
        description="False alarms on controls (same filters)."
      >
        <ControlsSummary dets={dets} />
      </Section>
    </div>
  );
}
