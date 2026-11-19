# Google Colab Snapshot

Arquivos salvos da sessao Colab Tesla T4:
- `content/colab_bridge.py`
- `content/tupilingo/restart_bridge.sh`
- `content/tupilingo/artifacts/approved_dataset/` (`manifest.jsonl` + `.flac` aprovados)

Nota: O checkpoint `tupi_vits_api_v1.pt` (139 MB) excede o limite de 100 MB do GitHub e nao foi commitado.
Para restaurar amanha em um novo Colab:
1. Suba o bridge Colab com `TUPILINGO_COLAB_TOKEN` e atualize `TUPILINGO_COLAB_URL` / `config.py`.
2. Rode `python -m voice_pipeline.scripts.deploy_to_colab`.
3. Dispare `POST /train_tupi_model` (`epochs=3`) para regenerar `tupi_vits_api_v1.pt` em ~4s.
