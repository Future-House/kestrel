"""Example user metric loaded via ``python:tests.custom_metrics:TaskCount`` in a profile."""

from kestrel.metrics import Dimension, Metric


class TaskCount(Metric):
    id, dimension, higher_is_better = "custom.task_count", Dimension.EXECUTABILITY, None

    def compute(self, ctx):
        return self.ok(len(ctx.artifact.tasks), "number of tasks")
