# physiocore-engine

[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](https://github.com/Freshair129/physio-core/blob/main/LICENSE)
![Python 3.13+](https://img.shields.io/badge/python-3.13%2B-blue.svg)
![Status: pre-release](https://img.shields.io/badge/status-pre--release-orange.svg)

A small, dependency-light **physiology engine for software agents**. Glands release
hormones into a blood compartment, hormones bind receptors, and the receptor signals
drive an autonomic layer and vital signs (heart rate, breathing, blood pressure).
You send a stimulus such as `acute_threat` and read back hormone levels and vitals
that rise, peak and recover over simulated time.

Use it when you want an AI agent, game character or virtual companion to carry
internal state that has **inertia and history** (stress that lingers, calm that takes
time to return) rather than a mood label that flips instantly.

> **This is an engineering simulation, not a medical model.** Parameter values are a
> mix of textbook ranges and hand-tuned design choices. Nothing here is validated
> against clinical data, and it must not be used for diagnosis, treatment or any
> health decision.

## Features

- **Endocrine layer**: glands, an HPA stress axis and circadian set-points
  (cortisol follows the local hour).
- **Blood layer**: plasma concentrations with half-life decay and simple hemodynamics.
- **Receptors**: binding and plasticity, so repeated exposure changes sensitivity.
- **Fast reflexes**: short surges that act before the slower hormone cascade.
- **Autonomic and vitals**: sympathetic/parasympathetic balance, vagal tone, heart
  rate, breathing, blood pressure.
- **Persistent state**: with a `base_path`, saved after every tick and restored at start.
- **Optional pub/sub bus**: drive it with messages instead of direct calls.
- **Offline and easy to test**: needs only PyYAML, no network,
  no LLM.

## Install

Requires Python 3.13 or newer.

```bash
pip install physiocore-engine
```

The package installs as `physiocore-engine` and is imported as `physio_core`.

To work on the code, install from source with the test tools:

```bash
git clone https://github.com/Freshair129/physio-core.git
cd physio-core
pip install -e ".[dev]"
```

The only runtime dependency is PyYAML. `requirements.txt` lists it with the test tools
for use without the project file.

## Quick start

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

In this run adrenaline rises from 10.0 to about 15.4 pg/mL and the heart rate from
about 72 to about 105 bpm. Cortisol has barely moved after five seconds: it follows a
slower cascade and peaks tens of minutes later. Cortisol's resting value depends on
the local hour, because it follows a circadian set-point, so your exact numbers will
differ.

PhysioCore logs only warnings by default (a stimulus it ignored, a state file it could
not use). To see startup and bus messages too, enable the `physio_core` logger:

```python
import logging
logging.basicConfig(level=logging.INFO)
```

### How `step_turn` works

`step_turn(chunks, zeitgebers, gap_sec)` first lets the body recover over `gap_sec`
seconds with no stimulus, then applies each chunk as an event.

| Argument | Meaning |
| --- | --- |
| `chunks` | List of dicts of `{trigger: intensity}`, intensity from 0 to 1. |
| `zeitgebers` | Time cues that shape the circadian state, for example `{"active": 0.5}`. |
| `gap_sec` | Seconds of rest simulated before the chunks are applied. |

The valid triggers are the `stimulus_mapping` keys in
`physio_core/configs/hormone_spec_ml.yaml` and the stress inputs of the HPA axis;
`body.known_triggers()` lists them all. An unknown name, or a value that is not a finite
number, is ignored with a warning; an intensity above 1 counts as 1. The result is a dict with `blood` (plasma level per hormone), `vitals`,
`autonomic`, `signals` (receptor signals), `binding` and `regulation`.

A stimulus is one event: its fast surge fires when it first appears or grows, not on
every tick. The chunks of one `step_turn` call share a single reaction latency, so
splitting a message into more chunks does not make it stronger. If you call
`step(stimuli, zeitgebers, dt)` yourself, a stimulus that stays present across calls
surges once; call with `{}` before the next separate event.

## How it fits together

```text
stimulus ──> reflex ─────────────┐
   │                             v
   └──> endocrine ──> blood ──> receptors ──> autonomic ──> vitals
        (glands, HPA,  (transport,  (binding,    (sympathetic /   (bpm, breathing,
         circadian)     half-life)   plasticity)  parasympathetic)  blood pressure)
```

## State on disk

Pass `base_path` to keep a body between runs. PhysioCore then saves it after every
emitted tick to `<base_path>/consciousness/state_memory/physio_core_state.json` and
resumes from it at start. Without `base_path` the body lives in memory only and nothing
is written.

For several bodies under one `base_path`, give each a `tenant_id` (one plain folder
name). Two running bodies must not share a file: the last one to save wins.

A state file that cannot be read is renamed, never overwritten, and the body starts
fresh with a warning.

## Driving it with a bus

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

## Project layout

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
| `physio_core/schema/`, `contract/` | What is published and accepted on the bus |
| `physio_core/bus.py` | `LocalBus` and the channel name |

## Limitations

- Not clinically validated; see the notice at the top.
- Pre-release: the public API (`step_turn`, payload shapes) may change before 1.0.
- Tuned for conversational and game-like time scales, not for precise physiology.
- Requires Python 3.13 or newer.

## Tests

```bash
python -m pytest
```

The suite runs offline.

## Contributing

Issues and pull requests are welcome. For a change to behaviour or parameters, please
describe the intent and add or update a test that shows it.

## License

Apache License 2.0. See [LICENSE](https://github.com/Freshair129/physio-core/blob/main/LICENSE).
