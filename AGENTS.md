# Kestrel agent instructions

Do not use dot separators in user interfaces. This includes middle dots and inline bullet glyphs between fields. Use natural wording, whitespace, separate lines, or table columns.

Use Kestrel’s existing tree dashboard for run reviews and demos. Add missing evidence, interactions, and harness coverage to that dashboard, with regression coverage. Do not create another run-review page to fill a dashboard gap.

## Workspace

`kestrel workspace` serves `src/kestrel/workspace` to a browser. The campaign store is the only record: add state to the store, never to the server or the page. The server starts work through `kestrel campaign` commands, so that a run outlives it. Put new operations in the store or controller first, then expose them.

`frontend/packages` holds the interface. `canvas/src/drawing.tsx` draws any graph and must not know what its blocks mean. `canvas/src/view.ts` and `workspace/src/research.ts` decide that for code and for research. Do not add a second graph, layout, or button implementation. `ui` holds the components that came from Feathers.

Show these separately, and never derive one from another: the state of the work, the result of its checks, and what the science supports. Draw a declared dependency, a delivered file, and a link inferred from source code differently. Show an unknown outcome or cost as unknown.

After changing `frontend/packages`, run `npm run check`, `npm test`, and `npm run workspace` in `frontend`, and commit the rebuilt files in `src/kestrel/workspace/assets`. Then run `node packages/workspace/test/browser.mjs`, which works through a campaign in Chrome with scripted agents.

## Provenance exports

Keep research observation passive by default. Require explicit opt-in for
advisory feedback and evaluate it separately from recording.

Use the native report and evidence models for observations, limitations, and
scientific annotations. Keep format integrations optional and outside capture
and evaluation. ASTRA supplements index aggregate files as publication inputs.
Preserve the origin of decisions and rationale, and require directly recorded
execution lineage before writing an execution provenance record.

Run focused report and verification tests before the full suite. Validate ASTRA
declarations with the matching upstream validator in a separate environment.
