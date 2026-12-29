# Contributing

This is a small, unofficial hobby project - contributions are welcome, but please open an issue
to discuss anything beyond a small fix before putting work into a PR.

## Non-negotiable rules

- Never change how the Smobot controls the fire. The controller's own PID loop stays in charge;
  nothing here sits in the control path.
- The only write this integration ever sends is the set point, clamped, and never sent
  automatically.
- The local API is unauthenticated HTTP - treat every payload as untrusted input.

## Setup

```bash
scripts/setup    # install dependencies into a venv
scripts/develop  # run a local Home Assistant with this integration loaded
scripts/lint     # ruff format + check (CI enforces this)
scripts/test     # pytest (CI enforces this)
```

Please add or update tests for any behavior change, especially around the coordinator's
offline-window handling and the config flow - those are the parts most likely to have subtle
edge cases.
