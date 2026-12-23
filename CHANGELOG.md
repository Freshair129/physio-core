# Changelog

## 2.5.0

Changes that can affect existing code:

- **No `base_path`, no file.** Without `base_path` a body now lives in memory only. It used
  to be saved next to the installed package, shared by every program in the environment.
  If such a file exists, a warning says where it is and how to keep using it.
- Unknown constructor arguments raise `TypeError` instead of being ignored.
- `tenant_id` must be one plain folder name; anything else raises `ValueError`.
- An intensity above 1 counts as 1. Values that are not finite numbers, and unknown trigger
  names, are ignored with a warning. A non-finite `dt` or `gap_sec` raises `ValueError`.
- `get_snapshot()` returns a copy.
- Problems are reported on the `physio_core` logger, not printed.

Fixes:

- An infinite intensity no longer disables the stress axis for good, and a state file
  already damaged that way recovers on load.
- State is saved by swapping in a complete file, so an interrupted save keeps the previous
  one. A file that cannot be used is renamed instead of overwritten, and one damaged
  section no longer costs the others.
- The payload schema and contract describe what is really published.
- The engine no longer advances Python's global random stream.

Also: `PhysioCore.known_triggers()`, a `state_version` field in the state file, and numpy is
no longer a dependency.

## 2.4.4

Not published on PyPI; included in 2.5.0. **Hormone and vitals numbers differ from 2.4.3.**

- A stimulus fires its fast surge once, when it appears or grows, not on every tick.
- Splitting a message into more chunks no longer makes it stronger.
- `acute_threat` and `panic_event` now reach the HPA axis, so cortisol rises after a threat.
- Cortisol weighs less on the sympathetic tone, so the heart rate settles after a threat.
