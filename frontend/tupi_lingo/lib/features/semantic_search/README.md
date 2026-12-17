# Semantic Search

## Overview
Provides multi-axis vocabulary search (lexical, Portuguese translation, morphological family, phonetic/IPA, and cultural context) with trie autocomplete and Supabase dictionary sync. (Empty `presentation/` directories are omitted.)

## Subdirectories & Boundaries
- Application: [./application/README.md](./application/README.md) - Riverpod providers for search execution, suggestions, and facets.
- Data: [./data/README.md](./data/README.md) - Local catalog index and remote Supabase dictionary datasource/repository.
- Domain: [./domain/README.md](./domain/README.md) - Search entities, repository contract, autocomplete trie, and ranking engines.
