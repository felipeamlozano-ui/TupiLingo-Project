# Rewards Particle System

## Overview
Zero-allocation pre-allocated particle pool for high-frame-rate celebratory bursts when opening reward chests.

## Interface
- `ArtifactParticle`: Mutable pooled particle state (`reset(...)`, `update(double dt)`).
- `ParticleMemoryPool`: Pre-allocated fixed-capacity particle pool with `spawnBurst(...)`, `update(double dt)`, `render(Canvas canvas)`, and `resetAll()`.

## Invariants
- Pre-allocates particle instances upfront to avoid GC allocations during animation ticks; inactive particles are skipped during `update` and `render`.

## Side Effects
- Draws active particles directly onto a Flutter `Canvas`.

## Verification
- Run: `flutter test`
