# Dashboard Data

## Overview
Data layer for the learner progress dashboard, providing JSON deserialization models and a cached HTTP repository implementation.

## Subdirectories & Boundaries
- `models`: [./models/README.md](./models/README.md) - `UserProgressStatsModel` JSON mapper.
- `repositories`: [./repositories/README.md](./repositories/README.md) - `DashboardRepositoryImpl` with a 30-second TTL static memory cache.
