# Curriculum Domain

## Overview
Pure domain layer modeling curriculum DAG nodes, learning objectives, repository contracts, and prerequisite unlocking algorithms.

## Subdirectories & Boundaries
- `entities`: [./entities/README.md](./entities/README.md) - `CurriculumNode`, `CurriculumNodeType`, and `LearningObjective`.
- `repositories`: [./repositories/README.md](./repositories/README.md) - Abstract `CurriculumRepository` contract.
- `services`: [./services/README.md](./services/README.md) - `PrerequisiteEngine` for unlock validation and Kahn topological sorting.
