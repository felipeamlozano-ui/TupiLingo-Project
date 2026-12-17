import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:supabase_flutter/supabase_flutter.dart';
import 'package:tupi_lingo/core/config/app_config.dart';
import 'package:tupi_lingo/core/logging/app_logger.dart';
import 'package:tupi_lingo/core/network/api_client.dart';
import 'package:tupi_lingo/core/security/crypto_engine.dart';
import 'package:tupi_lingo/core/security/developer_enclave_session.dart';
import 'package:tupi_lingo/core/theme/app_theme.dart';

/// Modal de autenticação criptográfica (Challenge-Response PBKDF2 + HMAC-SHA512 + TOTP)
/// para proteger o Enclave de Desenvolvedor.
class SecurityGateDialog {
  static Future<void> show(
    BuildContext context, {
    required VoidCallback onAuthorized,
  }) async {
    final passCtrl = TextEditingController();
    final totpCtrl = TextEditingController();
    bool showTotp = false;
    bool dialogLoading = false;
    String? dialogError;
    String? dialogNotice;

    try {
      await showDialog(
        context: context,
        barrierDismissible: false,
        builder: (ctx) => StatefulBuilder(
          builder: (dialogCtx, setDialogState) {
            return AlertDialog(
              backgroundColor: AppTheme.surface(dialogCtx),
              shape: RoundedRectangleBorder(
                borderRadius: BorderRadius.circular(20),
                side: BorderSide(color: AppTheme.border(dialogCtx)),
              ),
              title: Row(
                children: [
                  Icon(Icons.security_rounded, color: AppTheme.accent(dialogCtx), size: 28),
                  const SizedBox(width: 10),
                  Expanded(
                    child: Text(
                      'Enclave de Segurança Dev',
                      style: TextStyle(
                        color: AppTheme.textPrimary(dialogCtx),
                        fontWeight: FontWeight.bold,
                        fontSize: 18,
                      ),
                    ),
                  ),
                ],
              ),
              content: SingleChildScrollView(
                child: Column(
                  mainAxisSize: MainAxisSize.min,
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      'Acesso restrito ao proprietário. Autenticação Challenge-Response com prova criptográfica local (sessão de 30 minutos).',
                      style: TextStyle(color: AppTheme.textSecondary(dialogCtx), fontSize: 13),
                    ),
                    const SizedBox(height: 16),
                    if (dialogNotice != null) ...[
                      Container(
                        padding: const EdgeInsets.all(12),
                        decoration: BoxDecoration(
                          color: const Color(0xFF10B981).withValues(alpha: 0.12),
                          borderRadius: BorderRadius.circular(10),
                          border: Border.all(color: const Color(0xFF10B981).withValues(alpha: 0.4)),
                        ),
                        child: Row(
                          children: [
                            const Icon(Icons.verified_user_rounded, color: Color(0xFF10B981), size: 20),
                            const SizedBox(width: 8),
                            Expanded(
                              child: Text(
                                dialogNotice!,
                                style: const TextStyle(
                                  color: Color(0xFF10B981),
                                  fontSize: 12,
                                  fontWeight: FontWeight.w600,
                                ),
                              ),
                            ),
                          ],
                        ),
                      ),
                      const SizedBox(height: 12),
                    ],
                    if (dialogError != null) ...[
                      Container(
                        padding: const EdgeInsets.all(12),
                        decoration: BoxDecoration(
                          color: const Color(0xFFEF4444).withValues(alpha: 0.12),
                          borderRadius: BorderRadius.circular(10),
                          border: Border.all(color: const Color(0xFFEF4444).withValues(alpha: 0.4)),
                        ),
                        child: Row(
                          children: [
                            const Icon(Icons.error_outline_rounded, color: Color(0xFFEF4444), size: 18),
                            const SizedBox(width: 8),
                            Expanded(
                              child: Text(
                                dialogError!,
                                style: const TextStyle(
                                  color: Color(0xFFEF4444),
                                  fontSize: 12,
                                  fontWeight: FontWeight.w600,
                                ),
                              ),
                            ),
                          ],
                        ),
                      ),
                      const SizedBox(height: 12),
                    ],
                    TextField(
                      controller: passCtrl,
                      obscureText: true,
                      decoration: InputDecoration(
                        labelText: 'Master Passphrase',
                        labelStyle: TextStyle(color: AppTheme.textSecondary(dialogCtx)),
                        prefixIcon: Icon(Icons.password_rounded, color: AppTheme.accent(dialogCtx)),
                        filled: true,
                        fillColor: AppTheme.surfaceSubtle(dialogCtx),
                        border: OutlineInputBorder(borderRadius: BorderRadius.circular(12)),
                      ),
                    ),
                    if (showTotp) ...[
                      const SizedBox(height: 12),
                      TextField(
                        controller: totpCtrl,
                        keyboardType: TextInputType.number,
                        maxLength: 6,
                        decoration: InputDecoration(
                          labelText: 'Código TOTP (6 dígitos)',
                          labelStyle: TextStyle(color: AppTheme.textSecondary(dialogCtx)),
                          prefixIcon: Icon(Icons.pin_rounded, color: AppTheme.accent(dialogCtx)),
                          filled: true,
                          fillColor: AppTheme.surfaceSubtle(dialogCtx),
                          border: OutlineInputBorder(borderRadius: BorderRadius.circular(12)),
                        ),
                      ),
                    ],
                    const SizedBox(height: 16),
                    SizedBox(
                      width: double.infinity,
                      child: ElevatedButton.icon(
                        style: ElevatedButton.styleFrom(
                          backgroundColor: AppTheme.accent(dialogCtx),
                          foregroundColor: Colors.white,
                          padding: const EdgeInsets.symmetric(vertical: 12),
                          shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12)),
                        ),
                        icon: dialogLoading
                            ? const SizedBox(
                                width: 18,
                                height: 18,
                                child: CircularProgressIndicator(strokeWidth: 2, color: Colors.white),
                              )
                            : const Icon(Icons.lock_open_rounded, size: 18),
                        label: const Text('Desbloquear Enclave', style: TextStyle(fontWeight: FontWeight.bold)),
                        onPressed: dialogLoading
                            ? null
                            : () async {
                                final passphrase = passCtrl.text;
                                if (passphrase.trim().isEmpty) {
                                  setDialogState(() {
                                    dialogError = 'Por favor, insira a Master Passphrase.';
                                    dialogNotice = null;
                                  });
                                  return;
                                }

                                final userSub = Supabase.instance.client.auth.currentUser?.id;
                                if (userSub == null || userSub.isEmpty) {
                                  setDialogState(() {
                                    dialogError = 'Sessão Supabase ausente. Faça login novamente.';
                                    dialogNotice = null;
                                  });
                                  return;
                                }

                                setDialogState(() {
                                  dialogLoading = true;
                                  dialogError = null;
                                  dialogNotice = null;
                                });

                                try {
                                  final challengeRes = await ApiClient.post(
                                    '${AppConfig.backendBaseUrl}/api/v1/platform/auth/challenge/',
                                  );

                                  if (challengeRes.statusCode != 200) {
                                    setDialogState(() {
                                      dialogLoading = false;
                                      dialogError = challengeRes.statusCode == 403
                                          ? 'Acesso negado: conta não autorizada para o Enclave.'
                                          : 'Falha ao obter desafio do Enclave (${challengeRes.statusCode}).';
                                    });
                                    return;
                                  }

                                  final challengeData = jsonDecode(utf8.decode(challengeRes.bodyBytes)) as Map<String, dynamic>;
                                  final challengeNonce = challengeData['challenge_nonce']?.toString() ?? '';
                                  final timestamp = (challengeData['timestamp'] as num?)?.toInt() ?? 0;
                                  final totpRequired = challengeData['totp_required'] == true;

                                  if (challengeNonce.isEmpty || timestamp == 0) {
                                    setDialogState(() {
                                      dialogLoading = false;
                                      dialogError = 'Desafio criptográfico inválido recebido do servidor.';
                                    });
                                    return;
                                  }

                                  final totpCode = totpCtrl.text.trim();
                                  if (totpRequired && totpCode.length != 6) {
                                    setDialogState(() {
                                      showTotp = true;
                                      dialogLoading = false;
                                      dialogNotice = 'Informe o código TOTP de 6 dígitos do seu autenticador.';
                                    });
                                    return;
                                  }

                                  final proof = await CryptoEngine.instance.computeEnclaveProof(
                                    passphrase: passphrase,
                                    userSub: userSub,
                                    challengeNonce: challengeNonce,
                                    timestamp: timestamp,
                                  );

                                  final verifyRes = await ApiClient.post(
                                    '${AppConfig.backendBaseUrl}/api/v1/platform/auth/verify/',
                                    body: {
                                      'challenge_nonce': challengeNonce,
                                      'proof': proof,
                                      if (totpCode.isNotEmpty) 'totp_code': totpCode,
                                    },
                                  );

                                  if (verifyRes.statusCode == 200) {
                                    final verifyData = jsonDecode(utf8.decode(verifyRes.bodyBytes)) as Map<String, dynamic>;
                                    final sessionToken = verifyData['session_token']?.toString();
                                    final expiresIn = (verifyData['expires_in'] as num?)?.toInt() ??
                                        DeveloperEnclaveSession.kSessionDurationSeconds;

                                    if (sessionToken != null && sessionToken.isNotEmpty) {
                                      await DeveloperEnclaveSession.instance.unlock(
                                        sessionToken,
                                        durationSeconds: expiresIn,
                                      );
                                      AppLogger.sec('ENCLAVE_AUTH', 'Enclave desbloqueado via challenge-response.');
                                      if (dialogCtx.mounted) {
                                        Navigator.of(dialogCtx).pop();
                                        onAuthorized();
                                      }
                                      return;
                                    }
                                  }

                                  setDialogState(() {
                                    dialogLoading = false;
                                    dialogError = verifyRes.statusCode == 403
                                        ? 'Credenciais inválidas ou acesso não autorizado.'
                                        : 'Verificação recusada (${verifyRes.statusCode}).';
                                  });
                                } catch (_) {
                                  setDialogState(() {
                                    dialogLoading = false;
                                    dialogError = 'Erro ao comunicar com o servidor de autenticação.';
                                  });
                                }
                              },
                      ),
                    ),
                  ],
                ),
              ),
              actions: [
                TextButton(
                  onPressed: dialogLoading ? null : () => Navigator.of(dialogCtx).pop(),
                  child: const Text('Cancelar'),
                ),
              ],
            );
          },
        ),
      );
    } finally {
      passCtrl.dispose();
      totpCtrl.dispose();
    }
  }
}
