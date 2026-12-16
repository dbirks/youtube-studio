# ADR 0004: Three.js scene toolkit rather than video templates

- Status: Accepted
- Date: 2026-12-16

## Context
Owner likes isometric, clean, grid-aligned diagrams from TechRadar but wants new compositions for each short.

## Decision
Use Three.js as primary visual engine. Extract visual principles, not entire slide layouts. Provide optional reusable primitives; allow invented scene-specific code and palettes with restrained motion. Frame-driven deterministic rendering and sandboxed scene execution are proposed technical contracts; implementation must be validated.

## Alternatives and consequences
Rigid project templates constrain explanation; fully bespoke unbounded rendering is difficult to reproduce. Optional toolkit preserves creative latitude.

## Validation
Demo four different mental objects in purpose-built scenes; seek/render repeatedly at fixed time and verify consistent state. Compare style with TechRadar after Claude Design round.

See [architecture](../architecture.md), [product requirements](../product-spec.md), and [research ledger](../research/README.md) for related contracts and experiments.
