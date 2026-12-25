"""Streaming audit for a published sequence and fluorescence-score export."""

import csv
import io
import json
import sqlite3
from collections.abc import Iterator, Mapping
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import BinaryIO

from kestrel.verification import Result, Status, StreamingVerifier

VERIFIER_ID = "fluorescence_sft_handoff/v1"
QUESTION = "Report the published fluorescence assay score for this GFP variant."
SEQUENCE_PREFIX = QUESTION + "\nAmino acid sequence: "
MAX_JSONL_LINE = 1_048_576


def reference_rows(source: BinaryIO) -> Iterator[tuple[str, str, str]]:
    with io.TextIOWrapper(source, encoding="utf-8-sig", newline="") as text:
        reader = csv.DictReader(text, strict=True)
        if reader.fieldnames != ["variant_id", "sequence", "fluorescence_score"]:
            raise ValueError("The source CSV has an unexpected header.")
        for row in reader:
            values = (row["variant_id"], row["sequence"], row["fluorescence_score"])
            if None in row or not all(value and value.strip() for value in values):
                raise ValueError("The source CSV has a missing field or a malformed row.")
            yield values


def delivered_rows(source: BinaryIO) -> Iterator[tuple[str, str, str]]:
    while line := source.readline(MAX_JSONL_LINE + 1):
        if len(line) > MAX_JSONL_LINE:
            raise ValueError("A JSONL record exceeds 1 MiB.")
        record = json.loads(line)
        user, assistant = record["messages"]
        variant_id = record["variant_id"]
        prompt, score = user["content"], assistant["content"]
        if (
            user["role"] != "user"
            or assistant["role"] != "assistant"
            or not isinstance(variant_id, str)
            or not isinstance(prompt, str)
            or not isinstance(score, str)
        ):
            raise ValueError("A record has an invalid ID, message role, or content type.")
        if not prompt.startswith(SEQUENCE_PREFIX):
            raise ValueError("A user message is missing the declared sequence field.")
        yield variant_id, prompt.removeprefix(SEQUENCE_PREFIX), score


def check_export(inputs: Mapping[str, BinaryIO]) -> Result:
    # Index the frozen CSV on disk so matching works even when the source is unsorted.
    with TemporaryDirectory(prefix="kestrel-sequence-index-") as directory, closing(
        sqlite3.connect(Path(directory) / "reference.sqlite")
    ) as index:
        index.execute(
            "CREATE TABLE source (id TEXT PRIMARY KEY, sequence TEXT, score TEXT) WITHOUT ROWID"
        )
        try:
            index.executemany(
                "INSERT INTO source VALUES (?, ?, ?)", reference_rows(inputs["reference"])
            )
        except (ValueError, csv.Error, sqlite3.IntegrityError):
            return Result.missing_evidence("The source CSV is malformed or contains duplicate IDs.")

        previous_id = None
        output_count = 0
        try:
            for variant_id, sequence, score in delivered_rows(inputs["delivered"]):
                if previous_id is not None and variant_id <= previous_id:
                    return Result(
                        status=Status.FAILED, detail="Output IDs are duplicated or unsorted."
                    )
                previous_id = variant_id
                expected = index.execute(
                    "SELECT sequence, score FROM source WHERE id = ?", (variant_id,)
                ).fetchone()
                if expected is None:
                    return Result(
                        status=Status.FAILED, detail=f"Unexpected variant ID {variant_id!r}."
                    )
                if sequence != expected[0]:
                    return Result(
                        status=Status.FAILED, detail=f"The sequence differs for {variant_id!r}."
                    )
                if score != expected[1]:
                    return Result(
                        status=Status.FAILED, detail=f"The score differs for {variant_id!r}."
                    )
                output_count += 1
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            return Result(status=Status.FAILED, detail=f"The output schema is invalid. {exc}")
        (source_count,) = index.execute("SELECT COUNT(*) FROM source").fetchone()
    if output_count != source_count:
        return Result(
            status=Status.FAILED,
            detail=f"Reference records: {source_count}. Output records: {output_count}.",
        )
    return Result(
        status=Status.PASSED,
        detail=f"All {source_count} variant IDs, complete sequences, and exact scores match.",
    )


FLUORESCENCE_SFT_HANDOFF = StreamingVerifier(
    "deterministic",
    ("reference", "delivered"),
    "Compares the supplied data handoff. The upstream assay accuracy is outside scope.",
    check_export,
)
