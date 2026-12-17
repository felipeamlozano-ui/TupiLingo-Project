import 'package:flutter/material.dart';
import 'package:flutter/semantics.dart';
import 'package:tupi_lingo/features/settings/data/settings_service.dart';

/// Modos de filtro para daltonismo.
enum ColorBlindMode {
  none,
  protanopia,
  deuteranopia,
  tritanopia,
  achromatopsia;

  String get label {
    switch (this) {
      case ColorBlindMode.none:
        return 'Desativado';
      case ColorBlindMode.protanopia:
        return 'Protanopia (vermelho)';
      case ColorBlindMode.deuteranopia:
        return 'Deuteranopia (verde)';
      case ColorBlindMode.tritanopia:
        return 'Tritanopia (azul)';
      case ColorBlindMode.achromatopsia:
        return 'Acromatopsia (monocromático)';
    }
  }

  static ColorBlindMode fromString(String? value) {
    return ColorBlindMode.values.firstWhere(
      (e) => e.name == value,
      orElse: () => ColorBlindMode.none,
    );
  }
}

/// Utilitários centrais de acessibilidade do TupiLingo.
class AccessibilityHelpers {
  AccessibilityHelpers._();

  /// Anuncia uma mensagem para leitores de tela (TalkBack / VoiceOver)
  /// respeitando a direção de texto atual.
  static void announce(BuildContext context, String message) {
    if (message.trim().isEmpty) return;
    final direction = Directionality.maybeOf(context) ?? TextDirection.ltr;
    SemanticsService.sendAnnouncement(View.of(context), message, direction);
  }
}

/// Aplica matriz de correção/simulação de daltonismo sobre a árvore de widgets.
class ColorBlindFilter extends StatelessWidget {
  final ColorBlindMode mode;
  final Widget child;

  const ColorBlindFilter({
    super.key,
    required this.mode,
    required this.child,
  });

  static const List<double> _protanopiaMatrix = <double>[
    0.567, 0.433, 0.0, 0.0, 0.0,
    0.558, 0.442, 0.0, 0.0, 0.0,
    0.0, 0.242, 0.758, 0.0, 0.0,
    0.0, 0.0, 0.0, 1.0, 0.0,
  ];

  static const List<double> _deuteranopiaMatrix = <double>[
    0.625, 0.375, 0.0, 0.0, 0.0,
    0.7, 0.3, 0.0, 0.0, 0.0,
    0.0, 0.3, 0.7, 0.0, 0.0,
    0.0, 0.0, 0.0, 1.0, 0.0,
  ];

  static const List<double> _tritanopiaMatrix = <double>[
    0.95, 0.05, 0.0, 0.0, 0.0,
    0.0, 0.433, 0.567, 0.0, 0.0,
    0.0, 0.475, 0.525, 0.0, 0.0,
    0.0, 0.0, 0.0, 1.0, 0.0,
  ];

  static const List<double> _achromatopsiaMatrix = <double>[
    0.299, 0.587, 0.114, 0.0, 0.0,
    0.299, 0.587, 0.114, 0.0, 0.0,
    0.299, 0.587, 0.114, 0.0, 0.0,
    0.0, 0.0, 0.0, 1.0, 0.0,
  ];

  @override
  Widget build(BuildContext context) {
    if (mode == ColorBlindMode.none) return child;
    final List<double> matrix;
    switch (mode) {
      case ColorBlindMode.protanopia:
        matrix = _protanopiaMatrix;
        break;
      case ColorBlindMode.deuteranopia:
        matrix = _deuteranopiaMatrix;
        break;
      case ColorBlindMode.tritanopia:
        matrix = _tritanopiaMatrix;
        break;
      case ColorBlindMode.achromatopsia:
        matrix = _achromatopsiaMatrix;
        break;
      case ColorBlindMode.none:
        return child;
    }
    return ColorFiltered(
      colorFilter: ColorFilter.matrix(matrix),
      child: child,
    );
  }
}

/// Banner visual para eventos sonoros (ex.: acerto, erro, pronúncia),
/// exibido quando `SettingsService.instance.visualAudioCues` está ativo.
class VisualSoundCueBanner extends StatelessWidget {
  final String message;
  final IconData icon;
  final Color? accentColor;

  const VisualSoundCueBanner({
    super.key,
    required this.message,
    this.icon = Icons.graphic_eq_rounded,
    this.accentColor,
  });

  static void show(
    BuildContext context, {
    required String message,
    IconData icon = Icons.graphic_eq_rounded,
    Color? accentColor,
  }) {
    if (!SettingsService.instance.visualAudioCues) return;
    final messenger = ScaffoldMessenger.maybeOf(context);
    if (messenger == null) return;
    messenger.hideCurrentSnackBar();
    messenger.showSnackBar(
      SnackBar(
        behavior: SnackBarBehavior.floating,
        duration: const Duration(seconds: 2),
        backgroundColor: accentColor ?? const Color(0xFF0E5D4E),
        content: Row(
          children: [
            Icon(icon, color: Colors.white, size: 20),
            const SizedBox(width: 10),
            Expanded(
              child: Text(
                message,
                style: const TextStyle(
                  color: Colors.white,
                  fontWeight: FontWeight.w700,
                ),
              ),
            ),
          ],
        ),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final bg = accentColor ?? const Color(0xFF0E5D4E);
    return Semantics(
      liveRegion: true,
      label: message,
      child: Container(
        padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
        decoration: BoxDecoration(
          color: bg.withValues(alpha: 0.14),
          borderRadius: BorderRadius.circular(10),
          border: Border.all(color: bg, width: 1.5),
        ),
        child: Row(
          mainAxisSize: MainAxisSize.min,
          children: [
            Icon(icon, color: bg, size: 18),
            const SizedBox(width: 8),
            Flexible(
              child: Text(
                message,
                style: TextStyle(
                  color: bg,
                  fontWeight: FontWeight.w700,
                  fontSize: 13,
                ),
              ),
            ),
          ],
        ),
      ),
    );
  }
}
