/** Edit split / expected effect / targets of one variant (validated by the backend, logged). */
import { useEffect, useState } from 'react';
import { Button } from '@feathers/components/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@feathers/components/dialog';
import { Input } from '@feathers/components/input';
import { Label } from '@feathers/components/label';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@feathers/components/select';
import { Textarea } from '@feathers/components/textarea';
import { ActionError } from '@/components/ActionError';
import {
  ConflictError,
  DIRECTION_LABEL,
  editVariant,
  SPLIT_LABEL,
  type Direction,
  type Split,
  type VariantSetView,
} from '@/data';
import { useWrite } from './useWrite';

type Variant = VariantSetView['variant_set']['variants'][number];

export function VariantEditDialog({
  variant,
  view,
  onClose,
  onSaved,
  onConflict,
}: {
  variant: Variant | null;
  view: VariantSetView;
  onClose: () => void;
  onSaved: () => void;
  onConflict: (c: ConflictError) => void;
}) {
  const [split, setSplit] = useState<Split>('dev');
  const [direction, setDirection] = useState<Direction>('none');
  const [capability, setCapability] = useState('');
  const [targets, setTargets] = useState('');
  const [write, run, clear] = useWrite();

  useEffect(() => {
    if (!variant) return;
    setSplit(variant.split);
    setDirection(variant.expected_effect.direction);
    setCapability(variant.expected_effect.capability ?? '');
    setTargets(variant.targets.join('\n'));
    clear();
  }, [variant, clear]);

  const conflict = write.error instanceof ConflictError && write.error.code === 'conflict';
  useEffect(() => {
    if (conflict && write.error instanceof ConflictError) onConflict(write.error);
  }, [conflict, write.error, onConflict]);

  if (!variant) return null;
  // The backend is the authority on what is allowed; the UI offers only what it reports.
  const allowed = view.allowed_directions[variant.kind] ?? [];

  async function save() {
    if (!variant) return;
    const out = await run(() =>
      editVariant(view.path, view.sha256, variant.id, {
        split,
        expected_effect: { capability: capability.trim() || null, direction },
        targets: targets
          .split('\n')
          .map(t => t.trim())
          .filter(Boolean),
      })
    );
    if (out) onSaved();
  }
  return (
    <Dialog open onOpenChange={o => !o && !write.pending && onClose()}>
      <DialogContent className="max-w-lg">
        <DialogHeader>
          <DialogTitle>Edit {variant.id}</DialogTitle>
          <DialogDescription>
            Kind <b>{variant.kind}</b> (fixed). Changes are validated by the backend and logged as
            your edit.{' '}
            {variant.status === 'approved'
              ? 'This variant is approved: any change to its content returns it to “proposed” and it must be approved again.'
              : null}
          </DialogDescription>
        </DialogHeader>
        <form
          className="space-y-3"
          onSubmit={e => {
            e.preventDefault();
            void save();
          }}
        >
          <div className="space-y-1">
            <Label htmlFor="ve-split">Split</Label>
            <Select value={split} onValueChange={v => setSplit(v as Split)}>
              <SelectTrigger id="ve-split">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {(['dev', 'heldout'] as const).map(s => (
                  <SelectItem key={s} value={s}>
                    {SPLIT_LABEL[s]}
                    {s === 'heldout' ? ' (hidden from designers)' : ''}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div className="space-y-1">
            <Label htmlFor="ve-direction">Expected direction</Label>
            <Select value={direction} onValueChange={v => setDirection(v as Direction)}>
              <SelectTrigger id="ve-direction">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {allowed.map(d => (
                  <SelectItem key={d} value={d}>
                    {DIRECTION_LABEL[d]}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <p className="text-xs text-muted-foreground">
              Allowed for {variant.kind}: {allowed.join(', ')}.
            </p>
          </div>
          <div className="space-y-1">
            <Label htmlFor="ve-capability">Expected capability (empty for controls)</Label>
            <Input
              id="ve-capability"
              value={capability}
              onChange={e => setCapability(e.target.value)}
            />
          </div>
          <div className="space-y-1">
            <Label htmlFor="ve-targets">Targets (one capability id/tag per line)</Label>
            <Textarea
              id="ve-targets"
              rows={3}
              value={targets}
              onChange={e => setTargets(e.target.value)}
            />
          </div>
          {write.error && !conflict ? <ActionError error={write.error} /> : null}
          <DialogFooter>
            <Button type="button" variant="outline" disabled={write.pending} onClick={onClose}>
              Cancel
            </Button>
            <Button type="submit" disabled={write.pending}>
              {write.pending ? 'Saving…' : 'Save edit'}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
