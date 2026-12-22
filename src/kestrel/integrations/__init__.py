"""Optional runtime integrations. Import submodules directly; they need extras.

- ``kestrel.integrations.aviary_env``: Aviary Environment/TaskDataset + LDP agent adapter
  (``pip install 'fhkestrel[ldp]'``).
- ``kestrel.integrations.edison_usage``: read-only usage mapper for a duck-typed
  Edison ``get_job_event_usage`` client (no ``edison-client`` import).
- ``kestrel.integrations.edison``: Edison named-job ``AgentUnderTest`` (``[edison]`` extra
  for a live client; tests pass a fake). Submit path is ``create_task`` only.
- ``kestrel.integrations.kosmos``: Kosmos/Aries chat AUT (persona/project/``send_chat_message``).
- ``kestrel.integrations.kosmos_logs``: raw GET harvest into gitignored ``data/kosmos_logs/``.
- ``kestrel.integrations.kosmos_monitor``: passive read-only reattachment to an existing
  Aries session (``kestrel kosmos monitor``; optional local observation timeout only).
- ``kestrel.integrations.labllm_tasks`` and ``labllm_watch``: read-only checks of labllm task
  folders against a plan (``kestrel watch-tasks``). They do not import labllm.
"""
