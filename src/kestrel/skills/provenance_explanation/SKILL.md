---
name: provenance-explanation
description: Explain why an artifact or commit looks the way it does from Kestrel's saved records, checking every claim against the current bytes and changing nothing.
---

# Provenance explanation

Answer questions such as "why does `splits.json` contain this ID?" or "what was checked before commit `2b7deda`?" from records Kestrel already saved. Work read-only: do not run `kestrel audit`, edit `research.json` or coverage files, install hooks, create commits, or call a model. If the records cannot answer the question, say which record is missing.

## Locate the records

- From a commit, run `git log -1 --format='%(trailers:key=Kestrel-Session,valueonly)' <commit>` for its session IDs. With the saved sessions in hand, `kestrel findings --commits <commit>^! <sessions>` lists failures still open at the commit time. Add the format flag (`--claude`, `--codex`, `--gemini`, or `--opencode`) that matches the sessions. A missing trailer means Kestrel recorded no active session, not that no agent was involved.
- From an artifact, search a private export's `research.json` for its path in `observations[].artifact` and `findings[].evidence`. Each finding joins its observation by `observation_ref`; each source names its `session_id` and `source_path`. Check `manifest.json` against the export's files before relying on them.
- For reviewer attention, read a `kestrel.review_coverage/v1` file: each entry names a finding, evidence role, path, and the sha256 the reviewer viewed.

Search results, trailers, and file names are locators only. They show where to look and establish nothing about the current file.

## Check each claim against the current bytes

Before stating that a record describes the artifact, compute the sha256 of the file as it is now and compare it with the recorded `sha256`. If they differ, the record describes an earlier version: report it as stale and do not transfer its finding to the current file. When a finding has `spans`, quote only the bytes at the recorded offsets of the matching version, and give the path, line, and byte range.

Keep three kinds of statement apart:

- What the record states, cited by finding or observation reference.
- What you confirmed in the current bytes, with the hash you computed.
- What remains unknown, such as work outside the saved session, shell writes without an audit, or a missing session file.

A `Kestrel-Session` trailer records that a session was active when the commit was made. It does not establish that the commit contains the bytes a check examined, and an ordering of timestamps does not establish that one action caused another. A `passed` finding establishes only its named check; a viewed mark means a reviewer opened the evidence, not that they agreed with it.

## Answer

Lead with the direct answer, then list the supporting references and their hash comparison. Name stale or missing records with the same prominence as matching ones. Do not propose fixes unless asked.
