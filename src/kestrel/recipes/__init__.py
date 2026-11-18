"""Recipes (``kestrel.recipe/v1``): replayable build descriptions, the artifact of record.

``replay_recipe`` turns a recipe into an ``EvaluationArtifact`` without any agent or model;
``verify_artifact`` (``recipes.verifier``) runs the deterministic checks and the review gate.
"""

from __future__ import annotations

from kestrel.recipes.models import (
    RECIPE_SCHEMA_VERSION,
    Build,
    FieldMap,
    FilterStep,
    OriginalGrading,
    PerturbStep,
    Predicate,
    PythonStep,
    Recipe,
    RecipeAuthor,
    RecipeGrader,
    RecipeSource,
    RowFormat,
    Selection,
    SourceKind,
    UnpinnedSourceError,
    code_sha256,
    dump_recipe,
    load_recipe,
)
from kestrel.recipes.replay import (
    RECIPE_REPLAY_VERSION,
    HashMismatch,
    ReplayReport,
    ReplayResult,
    SourceNotCached,
    UnlockedRecipe,
    artifact_task_digest,
    lock_recipe,
    replay_recipe,
)
from kestrel.recipes.steps import PERTURBATIONS, RecipeError, UndeclaredGradingChange

__all__ = [
    "PERTURBATIONS",
    "RECIPE_REPLAY_VERSION",
    "RECIPE_SCHEMA_VERSION",
    "Build",
    "FieldMap",
    "FilterStep",
    "HashMismatch",
    "OriginalGrading",
    "PerturbStep",
    "Predicate",
    "PythonStep",
    "Recipe",
    "RecipeAuthor",
    "RecipeError",
    "RecipeGrader",
    "RecipeSource",
    "ReplayReport",
    "ReplayResult",
    "RowFormat",
    "Selection",
    "SourceKind",
    "SourceNotCached",
    "UndeclaredGradingChange",
    "UnlockedRecipe",
    "UnpinnedSourceError",
    "artifact_task_digest",
    "code_sha256",
    "dump_recipe",
    "load_recipe",
    "lock_recipe",
    "replay_recipe",
]
