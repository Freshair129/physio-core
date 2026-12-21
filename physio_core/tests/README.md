# PhysioCore tests

Run from the repository root:

```bash
python -m pytest
```

Every test builds its body under a temporary `base_path`, so no state file is written
into the repository.
