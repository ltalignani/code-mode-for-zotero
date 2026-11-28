# 3. Scripts run in an isolated child process

Date: 2026-11-28 · Status: accepted

**Context.** Scripts come from a model, and PDF text can carry instructions aimed at it.

**Decision.** Run each script in a child process with no database handle and an allowlisted JSON RPC back to the server; isolate it with `sandbox-exec` on macOS and a network namespace on Linux; apply resource limits; refuse to run unless isolation is full, except with an explicit `relaxed` setting.

**Consequences.** Windows is unsupported until it has an equivalent. `--check-sandbox` lets users verify their machine.
