# physio_core package

Source for the physiology engine. See the [top-level README](../README.md) for
installation, usage and limitations.

**Version**: 2.5.0 (pre-release)

## Overview

`PhysioCore` simulates an endocrine system, blood circulation and an autonomic
nervous system, and produces a continuous, time-aware state that other components
can read. It is an engineering simulation, not a medical model.

## Structure

Logic lives in `logic/`, one folder per layer:

| Layer | Role |
| --- | --- |
| [endocrine](logic/endocrine/) | Glands (HPA axis, circadian control) and hormone secretion such as cortisol, adrenaline, oxytocin |
| [blood](logic/blood/) | Hormone transport, plasma concentration, half-life decay |
| [receptor](logic/receptor/) | Target-tissue binding and the resulting effect |
| [reflex](logic/reflex/) | Fast, pre-cognitive responses to stimuli |
| [autonomic](logic/autonomic/) | Sympathetic and parasympathetic balance (vagal tone) |
| [vitals](logic/vitals/) | Heart rate, respiration, blood pressure |

## Other files

- `physio_core.py`: the `PhysioCore` class and its main loop.
- `bus.py`: `LocalBus`, a small in-process publish/subscribe bus.
- `configs/`: hormone specification, basal levels and decay constants.
- `contract/`, `schema/`: what the engine publishes and accepts on the bus.
- `validation/`: early design drafts. The engine does not use them, they do not
  describe the current payload, and they are not part of the installed package.
- `tests/`: the offline test suite.

## Design rules

- **Layering**: logic stays in `logic/`, one layer per folder, to keep the
  dependencies between layers explicit.
- **Independence**: the engine knows nothing about memory, language or personas. It
  reflects physiology only, and callers decide what a state means.
