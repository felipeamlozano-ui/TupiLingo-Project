# Contributing to TupiLingo

> **Aviso de Licença:** O **TupiLingo** é um software **proprietário — todos os direitos reservados** ([LICENSE](LICENSE)), de coautoria exclusiva de **Felipe A. M. Lozano**, **Rafael Nuintin** e **Daniel Godoi de Moraes**. Não é permitida a cópia, redistribuição, modificação ou uso comercial/derivado sem autorização prévia e expressa por escrito. Contribuições só são aceitas mediante convite ou aprovação direta dos coautores.

---

## 1. Visão geral da arquitetura

| Diretório | Stack / Responsabilidade |
| :--- | :--- |
| `frontend/tupi_lingo/` | App **Flutter** (UI, lições, loja, offline outbox, acessibilidade WCAG) |
| `backend/` | API **Django / Python**, segurança/OTP, telemetria, pedagogia e OCR |
| `backend/voice_pipeline/` | Pipeline de voz (Control Plane + Data Plane, G2P Tupi, Security Bunker 5-gates, Colab bridge) |
| `native/tupi_wgpu_engine/` | Engine nativa em **Rust / wgpu** |
| `proto/` | Definições Protocol Buffers (`tupilingo.proto`) |
| `supabase/` | Migrações de banco de dados |
| `qa/` | Suíte de QA e testes automatizados |

---

## 2. Como reportar bugs ou sugerir melhorias

Mesmo sem acesso de escrita ao repositório, você pode colaborar com:
- **Relatos detalhados de bugs** usando o [template de Bug Report](.github/ISSUE_TEMPLATE/bug_report.yml)
- **Sugestões pedagógicas, filológicas ou técnicas** usando o [template de Feature Request](.github/ISSUE_TEMPLATE/feature_request.yml)
- **Falhas de segurança** reportadas **exclusivamente em privado** (veja [SECURITY.md](SECURITY.md))

---

## 3. Para colaboradores autorizados

### Verificações antes de abrir PR
```powershell
# Frontend (Flutter)
cd frontend\tupi_lingo
flutter analyze lib/<arquivo_alterado>.dart

# Backend / Voice Pipeline (Python)
cd backend
.\venv\Scripts\python.exe -m pytest <teste_afetado>
```

### Convenções
- Commits no padrão **Conventional Commits** (`feat(frontend): ...`, `fix(voice): ...`, `security(enclave): ...`, `docs: ...`).
- **Nunca** commite `.env`, `.env.local`, chaves de API, tokens do Colab, bancos `.db` locais, áudios privados ou dados pessoais de usuários.
- Mudanças em `backend/voice_pipeline/` não devem adicionar dependências pesadas de ML ao `requirements.txt` serverless da Vercel (use `requirements-colab.txt` / `requirements-ml.txt`).
- Preencha integralmente o [template de Pull Request](.github/PULL_REQUEST_TEMPLATE.md).
- Ao enviar uma contribuição aceita, você confirma que possui os direitos sobre o material enviado e autoriza sua incorporação ao projeto proprietário **TupiLingo** sob titularidade de **Felipe A. M. Lozano**, **Rafael Nuintin** e **Daniel Godoi de Moraes**.
