## Resumo
Descreva objetivamente a alteração realizada e o contexto.

## Área afetada
- [ ] `frontend` (Flutter)
- [ ] `backend` (API / segurança / telemetria)
- [ ] `voice_pipeline` (síntese / G2P / bunker / Colab)
- [ ] `pedagogico` / `ocr_pipeline`
- [ ] `native/tupi_wgpu_engine`
- [ ] `supabase` / `proto` / `docs` / `ci`

## Checklist de verificação
- [ ] Testes ou `flutter analyze` executados apenas nos módulos afetados e passando
- [ ] Nenhum segredo (`.env`, tokens, chaves Supabase, `X-Colab-Token` real) incluído no diff
- [ ] Dependências pesadas de ML mantidas fora do `requirements.txt` serverless da Vercel
- [ ] Acessibilidade (WCAG) / segurança / compatibilidade offline verificadas quando aplicável
- [ ] Contribuição respeita a [LICENSE](LICENSE) proprietária (todos os direitos reservados — **Felipe A. M. Lozano**, **Rafael Nuintin** e **Daniel Godoi de Moraes**)
