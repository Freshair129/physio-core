# PhysioCore

PhysioCore simulates a body for a software agent: glands release hormones into a
blood compartment, hormones bind receptors, and the receptor signals drive an
autonomic layer and vital signs (heart rate, breathing, blood pressure). You send it
a stimulus such as `acute_threat` and read back hormone levels and vitals that rise,
peak and recover over simulated time.

**This is an engineering simulation, not a medical model.** Parameter values are a mix
of textbook ranges and hand-tuned design choices; nothing here is validated against
clinical data, and it must not be used for diagnosis, treatment or any health decision.

## Status

Pre-release. Licensed under the Apache License 2.0 (see `LICENSE`).

## Install

Python 3.13 or newer.

```bash
pip install -e ".[dev]"
```

Runtime dependencies are PyYAML and numpy. `requirements.txt` lists the same packages
for use without the project file.

## Example

```python
import tempfile
from physio_core import PhysioCore, DEFAULT_CONFIG

body = PhysioCore(config_path=DEFAULT_CONFIG, base_path=tempfile.mkdtemp())
rest = body.step_turn([{}], {"active": 0.5}, gap_sec=0)
after = body.step_turn([{"acute_threat": 0.8}], {"active": 0.5}, gap_sec=30)
for hormone in ("ESC_H01_ADRENALINE", "ESC_H02_CORTISOL"):
    print(hormone, round(rest["blood"][hormone], 2), "->", round(after["blood"][hormone], 2))
print("heart rate", rest["vitals"]["bpm"], "->", after["vitals"]["bpm"], "bpm")
print("blood pressure", after["vitals"]["bp"])
```

PhysioCore is silent by default. To see startup and bus messages, enable the
`physio_core` logger: `logging.basicConfig(level=logging.INFO)`.

Adrenaline rises from 10.0 to about 15.4 pg/mL and the heart rate from about 72 to
about 105 bpm. Cortisol has barely moved after five seconds: it follows a slower
cascade and peaks tens of minutes later. Cortisol's resting value depends on the local
hour, because it follows a circadian set-point.

`step_turn(chunks, zeitgebers, gap_sec)` first lets the body recover over `gap_sec`
seconds with no stimulus, then applies each chunk as an event. A chunk is a dict of
`{trigger: intensity}` with intensity from 0 to 1. The triggers are the
`stimulus_mapping` keys in `physio_core/configs/hormone_spec_ml.yaml`
(`PhysioCore.stimulus_map` lists them at runtime). The result has `blood` (plasma
level per hormone), `vitals`, `autonomic`, `signals` (receptor signals), `binding` and
`regulation`.

## State on disk

PhysioCore saves its state after every emitted tick to
`<base_path>/consciousness/state_memory/physio_core_state.json` and resumes from it at
start. Pass `base_path` to choose where; without it the folder is created next to the
package. The file is git-ignored.

## Using a bus

PhysioCore can also be driven by publish/subscribe messages. Pass any object with
`subscribe(channel, callback, system_id=None)` and
`publish(channel, payload, system_id=None)`; `physio_core.LocalBus` is a small
in-process one.

```python
from physio_core import PhysioCore, LocalBus, BUS_PHYSICAL, DEFAULT_CONFIG

bus = LocalBus()
body = PhysioCore(config_path=DEFAULT_CONFIG, bus=bus, base_path="./run")
bus.subscribe(BUS_PHYSICAL, lambda p: print(p["vitals"]["bpm"]) if "vitals" in p else None)
bus.publish(BUS_PHYSICAL, {"event_type": "STIMULUS_PERCEIVED",
                           "stimulus_chunks": [{"physio_signal": {"acute_threat": 0.8}}]})
```

## Layout

| Path | Contents |
| --- | --- |
| `physio_core/physio_core.py` | `PhysioCore`: runs the pipeline, saves and loads state |
| `physio_core/logic/endocrine/` | Glands, HPA stress axis, circadian set-points |
| `physio_core/logic/blood/` | Hormone transport, decay, hemodynamics |
| `physio_core/logic/receptor/` | Receptor binding and plasticity |
| `physio_core/logic/reflex/` | Fast reflex surges |
| `physio_core/logic/autonomic/` | Sympathetic and parasympathetic tone |
| `physio_core/logic/vitals/` | Heart rate, breathing, vagus tone |
| `physio_core/configs/` | Model parameters and the hormone specification |
| `physio_core/schema/`, `contract/`, `validation/` | Payload schemas and coherence rules |
| `physio_core/bus.py` | `LocalBus` and the channel name |

## Tests

```bash
python -m pytest
```

The suite runs offline.
