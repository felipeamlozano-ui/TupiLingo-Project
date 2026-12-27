import 'package:flutter/material.dart';

import '../delivery/voice_pack_models.dart';
import '../domain/tts_contract.dart';
import 'tupi_speech_controller.dart';

/// Botão acessível de reprodução neural Tupi com controle Normal (1.0x) e
/// Devagar (neural `length_scale = 1.25`), progresso de download e fallback offline.
class VoiceAudioButton extends StatelessWidget {
  const VoiceAudioButton({
    super.key,
    required this.text,
    required this.controller,
    this.compact = false,
    this.accentColor = const Color(0xFF0E5D4E),
    this.mutedColor = const Color(0xFF565D6D),
  });

  final String text;
  final TupiSpeechController controller;
  final bool compact;
  final Color accentColor;
  final Color mutedColor;

  @override
  Widget build(BuildContext context) {
    final String normalizedTarget = TupiSpeechController.normalizeText(text);
    if (normalizedTarget.isEmpty) {
      return const SizedBox.shrink();
    }

    return AnimatedBuilder(
      animation: controller,
      builder: (context, _) {
        final VoicePackStatus status = controller.packStatus;
        final bool isDownloading = status.state == VoicePackState.downloading ||
            status.state == VoicePackState.verifying;
        final bool isOfflineUnavailable = controller.isOfflineUnavailable;

        final String? activeNormalized = controller.activeText == null
            ? null
            : TupiSpeechController.normalizeText(controller.activeText!);
        final bool isActiveItem = activeNormalized == normalizedTarget;

        final bool isNormalActive =
            isActiveItem && controller.activeSpeed == SpeechSpeed.normal;
        final bool isSlowActive =
            isActiveItem && controller.activeSpeed == SpeechSpeed.slow;

        final bool isSynthesizingNormal =
            isNormalActive && controller.isSynthesizing;
        final bool isSpeakingNormal = isNormalActive && controller.isSpeaking;

        final bool isSynthesizingSlow =
            isSlowActive && controller.isSynthesizing;
        final bool isSpeakingSlow = isSlowActive && controller.isSpeaking;

        if (isDownloading) {
          final double progress = status.progress.clamp(0.0, 1.0);
          final int pct = (progress * 100).round();
          final String label = status.state == VoicePackState.verifying
              ? 'Verificando pacote de voz'
              : 'Baixando pacote de voz ($pct%)';

          return Semantics(
            button: false,
            liveRegion: true,
            label: 'Baixando pacote de voz',
            value: status.state == VoicePackState.verifying
                ? 'Verificando integridade'
                : '$pct%',
            child: Container(
              padding: EdgeInsets.symmetric(
                horizontal: compact ? 10 : 14,
                vertical: compact ? 6 : 8,
              ),
              decoration: BoxDecoration(
                color: accentColor.withValues(alpha: 0.08),
                borderRadius: BorderRadius.circular(14),
                border: Border.all(
                  color: accentColor.withValues(alpha: 0.25),
                ),
              ),
              child: Row(
                mainAxisSize: MainAxisSize.min,
                children: [
                  SizedBox(
                    width: 16,
                    height: 16,
                    child: CircularProgressIndicator(
                      value: progress > 0 && status.state == VoicePackState.downloading
                          ? progress
                          : null,
                      strokeWidth: 2.2,
                      color: accentColor,
                    ),
                  ),
                  const SizedBox(width: 8),
                  Text(
                    label,
                    style: TextStyle(
                      fontSize: compact ? 11 : 12,
                      fontWeight: FontWeight.w700,
                      color: accentColor,
                    ),
                  ),
                ],
              ),
            ),
          );
        }

        if (isOfflineUnavailable) {
          final String label = status.state == VoicePackState.corrupted
              ? 'Pacote de voz corrompido'
              : 'Áudio offline indisponível';

          return Semantics(
            button: true,
            enabled: false,
            label: 'Áudio offline indisponível',
            hint: status.errorMessage ?? 'Baixe o pacote de voz para ouvir.',
            child: Tooltip(
              message: status.errorMessage?.isNotEmpty == true
                  ? status.errorMessage!
                  : 'Baixe o pacote de voz para ouvir offline.',
              child: Material(
                color: mutedColor.withValues(alpha: 0.08),
                borderRadius: BorderRadius.circular(14),
                child: InkWell(
                  borderRadius: BorderRadius.circular(14),
                  onTap: () => controller.speak(text, speed: SpeechSpeed.normal),
                  child: Container(
                    constraints: BoxConstraints(minHeight: compact ? 36 : 44),
                    padding: EdgeInsets.symmetric(
                      horizontal: compact ? 10 : 14,
                      vertical: compact ? 6 : 8,
                    ),
                    decoration: BoxDecoration(
                      borderRadius: BorderRadius.circular(14),
                      border: Border.all(
                        color: mutedColor.withValues(alpha: 0.28),
                      ),
                    ),
                    child: Row(
                      mainAxisSize: MainAxisSize.min,
                      children: [
                        Icon(
                          Icons.volume_off_rounded,
                          size: compact ? 16 : 18,
                          color: mutedColor,
                        ),
                        const SizedBox(width: 6),
                        Text(
                          label,
                          style: TextStyle(
                            fontSize: compact ? 11 : 12,
                            fontWeight: FontWeight.w700,
                            color: mutedColor,
                          ),
                        ),
                      ],
                    ),
                  ),
                ),
              ),
            ),
          );
        }

        final String? errorText = controller.lastError;

        return Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment:
              compact ? CrossAxisAlignment.start : CrossAxisAlignment.center,
          children: [
            Wrap(
              spacing: 8,
              runSpacing: 8,
              alignment: compact ? WrapAlignment.start : WrapAlignment.center,
              crossAxisAlignment: WrapCrossAlignment.center,
              children: [
                _SpeechActionChip(
                  semanticLabel: isSpeakingNormal
                      ? 'Parar pronúncia em Tupi'
                      : 'Ouvir pronúncia em Tupi',
                  icon: isSpeakingNormal
                      ? Icons.stop_rounded
                      : Icons.volume_up_rounded,
                  label: compact ? '1.0x' : 'Ouvir 1.0x',
                  isLoading: isSynthesizingNormal,
                  isActive: isSpeakingNormal || isSynthesizingNormal,
                  compact: compact,
                  accentColor: accentColor,
                  onTap: () {
                    if (isSpeakingNormal || isSynthesizingNormal) {
                      controller.stop();
                    } else {
                      controller.speak(text, speed: SpeechSpeed.normal);
                    }
                  },
                ),
                _SpeechActionChip(
                  semanticLabel: isSpeakingSlow
                      ? 'Parar pronúncia devagar em Tupi'
                      : 'Ouvir devagar',
                  icon: isSpeakingSlow
                      ? Icons.stop_rounded
                      : Icons.slow_motion_video_rounded,
                  label: 'Devagar',
                  isLoading: isSynthesizingSlow,
                  isActive: isSpeakingSlow || isSynthesizingSlow,
                  compact: compact,
                  accentColor: accentColor,
                  outlined: true,
                  onTap: () {
                    if (isSpeakingSlow || isSynthesizingSlow) {
                      controller.stop();
                    } else {
                      controller.speak(text, speed: SpeechSpeed.slow);
                    }
                  },
                ),
              ],
            ),
            if (errorText != null &&
                errorText.isNotEmpty &&
                (isActiveItem || !controller.isSpeaking)) ...[
              const SizedBox(height: 6),
              Semantics(
                liveRegion: true,
                label: errorText,
                child: Text(
                  errorText,
                  style: TextStyle(
                    fontSize: 11,
                    fontWeight: FontWeight.w600,
                    color: mutedColor,
                  ),
                  textAlign: compact ? TextAlign.start : TextAlign.center,
                ),
              ),
            ],
          ],
        );
      },
    );
  }
}

class _SpeechActionChip extends StatelessWidget {
  const _SpeechActionChip({
    required this.semanticLabel,
    required this.icon,
    required this.label,
    required this.isLoading,
    required this.isActive,
    required this.compact,
    required this.accentColor,
    required this.onTap,
    this.outlined = false,
  });

  final String semanticLabel;
  final IconData icon;
  final String label;
  final bool isLoading;
  final bool isActive;
  final bool compact;
  final Color accentColor;
  final VoidCallback onTap;
  final bool outlined;

  @override
  Widget build(BuildContext context) {
    final Color backgroundColor = isActive
        ? accentColor
        : outlined
            ? Colors.transparent
            : accentColor.withValues(alpha: 0.12);
    final Color foregroundColor = isActive ? Colors.white : accentColor;
    final Color borderColor = isActive
        ? accentColor
        : accentColor.withValues(alpha: outlined ? 0.45 : 0.25);

    return Semantics(
      button: true,
      enabled: true,
      label: semanticLabel,
      child: Material(
        color: backgroundColor,
        borderRadius: BorderRadius.circular(14),
        child: InkWell(
          borderRadius: BorderRadius.circular(14),
          onTap: onTap,
          child: Container(
            constraints: BoxConstraints(
              minHeight: compact ? 36 : 44,
              minWidth: compact ? 44 : 52,
            ),
            padding: EdgeInsets.symmetric(
              horizontal: compact ? 10 : 14,
              vertical: compact ? 6 : 8,
            ),
            decoration: BoxDecoration(
              borderRadius: BorderRadius.circular(14),
              border: Border.all(color: borderColor, width: 1.2),
            ),
            child: Row(
              mainAxisSize: MainAxisSize.min,
              children: [
                if (isLoading)
                  SizedBox(
                    width: compact ? 14 : 16,
                    height: compact ? 14 : 16,
                    child: CircularProgressIndicator(
                      strokeWidth: 2,
                      color: foregroundColor,
                    ),
                  )
                else
                  Icon(icon, size: compact ? 16 : 18, color: foregroundColor),
                const SizedBox(width: 6),
                Text(
                  label,
                  style: TextStyle(
                    fontSize: compact ? 12 : 13,
                    fontWeight: FontWeight.w800,
                    color: foregroundColor,
                  ),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}
