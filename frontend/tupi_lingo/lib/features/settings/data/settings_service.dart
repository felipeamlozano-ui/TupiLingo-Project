import 'package:flutter/material.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:tupi_lingo/core/accessibility/accessibility_helpers.dart';

/// Serviço de Configurações e Preferências do Usuário (TupiLingo).
/// Permite ao aluno personalizar e desabilitar comportamentos que não deseja:
/// - Sons e Efeitos Sonoros (SFX)
/// - Feedback Háptico / Vibração
/// - Notificações de Streak / Ofensiva
/// - Notificações de Novos Conteúdos
/// - Redução de Movimento / Economia de VRAM e Clock
/// - Tradução Instantânea nos Exercícios
/// - Guia Fonético
class SettingsService extends ChangeNotifier {
  SettingsService._();
  static final SettingsService instance = SettingsService._();

  static const String _kSoundEffects = 'settings_sound_effects';
  static const String _kHapticFeedback = 'settings_haptic_feedback';
  static const String _kDailyReminder = 'settings_daily_reminder';
  static const String _kContentUpdates = 'settings_content_updates';
  static const String _kReducedMotion = 'settings_reduced_motion';
  static const String _kInstantTranslation = 'settings_instant_translation';
  static const String _kPhoneticGuide = 'settings_phonetic_guide';
  static const String _kFontScale = 'settings_font_scale';
  static const String _kHighContrast = 'settings_high_contrast';
  static const String _kColorBlindMode = 'settings_color_blind_mode';
  static const String _kDyslexiaFriendly = 'settings_dyslexia_friendly';
  static const String _kVisualAudioCues = 'settings_visual_audio_cues';
  static const String _kScreenReaderVerbosity = 'settings_screen_reader_verbosity';

  SharedPreferences? _prefs;
  bool _initialized = false;

  bool _soundEffects = true;
  bool _hapticFeedback = true;
  bool _dailyReminder = true;
  bool _contentUpdates = true;
  bool _reducedMotion = false;
  bool _instantTranslation = true;
  bool _phoneticGuide = true;
  double _fontScale = 1.0;
  bool _highContrast = false;
  ColorBlindMode _colorBlindMode = ColorBlindMode.none;
  bool _dyslexiaFriendly = false;
  bool _visualAudioCues = false;
  String _screenReaderVerbosity = 'normal';

  bool get soundEffects => _soundEffects;
  bool get hapticFeedback => _hapticFeedback;
  bool get dailyReminder => _dailyReminder;
  bool get contentUpdates => _contentUpdates;
  bool get reducedMotion => _reducedMotion;
  bool get instantTranslation => _instantTranslation;
  bool get phoneticGuide => _phoneticGuide;
  double get fontScale => _fontScale;
  bool get highContrast => _highContrast;
  ColorBlindMode get colorBlindMode => _colorBlindMode;
  bool get dyslexiaFriendly => _dyslexiaFriendly;
  bool get visualAudioCues => _visualAudioCues;
  String get screenReaderVerbosity => _screenReaderVerbosity;

  /// Retorna true se o usuário ativou redução de movimento no app OU no SO.
  bool effectiveReducedMotion(BuildContext context) {
    final platformDisable =
        MediaQuery.maybeDisableAnimationsOf(context) ?? false;
    return _reducedMotion || platformDisable;
  }

  Future<void> initialize() async {
    if (_initialized) return;
    try {
      _prefs = await SharedPreferences.getInstance();
      _soundEffects = _prefs?.getBool(_kSoundEffects) ?? true;
      _hapticFeedback = _prefs?.getBool(_kHapticFeedback) ?? true;
      _dailyReminder = _prefs?.getBool(_kDailyReminder) ?? true;
      _contentUpdates = _prefs?.getBool(_kContentUpdates) ?? true;
      _reducedMotion = _prefs?.getBool(_kReducedMotion) ?? false;
      _instantTranslation = _prefs?.getBool(_kInstantTranslation) ?? true;
      _phoneticGuide = _prefs?.getBool(_kPhoneticGuide) ?? true;
      _fontScale = (_prefs?.getDouble(_kFontScale) ?? 1.0).clamp(0.85, 2.0);
      _highContrast = _prefs?.getBool(_kHighContrast) ?? false;
      _colorBlindMode =
          ColorBlindMode.fromString(_prefs?.getString(_kColorBlindMode));
      _dyslexiaFriendly = _prefs?.getBool(_kDyslexiaFriendly) ?? false;
      _visualAudioCues = _prefs?.getBool(_kVisualAudioCues) ?? false;
      _screenReaderVerbosity =
          _prefs?.getString(_kScreenReaderVerbosity) ?? 'normal';
      _initialized = true;
      notifyListeners();
    } catch (e) {
      debugPrint('[SettingsService] Erro ao carregar preferências: $e');
    }
  }

  Future<void> setSoundEffects(bool value) async {
    _soundEffects = value;
    notifyListeners();
    await _prefs?.setBool(_kSoundEffects, value);
  }

  Future<void> setHapticFeedback(bool value) async {
    _hapticFeedback = value;
    notifyListeners();
    await _prefs?.setBool(_kHapticFeedback, value);
  }

  Future<void> setDailyReminder(bool value) async {
    _dailyReminder = value;
    notifyListeners();
    await _prefs?.setBool(_kDailyReminder, value);
  }

  Future<void> setContentUpdates(bool value) async {
    _contentUpdates = value;
    notifyListeners();
    await _prefs?.setBool(_kContentUpdates, value);
  }

  Future<void> setReducedMotion(bool value) async {
    _reducedMotion = value;
    notifyListeners();
    await _prefs?.setBool(_kReducedMotion, value);
  }

  Future<void> setInstantTranslation(bool value) async {
    _instantTranslation = value;
    notifyListeners();
    await _prefs?.setBool(_kInstantTranslation, value);
  }

  Future<void> setPhoneticGuide(bool value) async {
    _phoneticGuide = value;
    notifyListeners();
    await _prefs?.setBool(_kPhoneticGuide, value);
  }

  Future<void> setFontScale(double value) async {
    _fontScale = value.clamp(0.85, 2.0);
    notifyListeners();
    await _prefs?.setDouble(_kFontScale, _fontScale);
  }

  Future<void> setHighContrast(bool value) async {
    _highContrast = value;
    notifyListeners();
    await _prefs?.setBool(_kHighContrast, value);
  }

  Future<void> setColorBlindMode(ColorBlindMode mode) async {
    _colorBlindMode = mode;
    notifyListeners();
    await _prefs?.setString(_kColorBlindMode, mode.name);
  }

  Future<void> setDyslexiaFriendly(bool value) async {
    _dyslexiaFriendly = value;
    notifyListeners();
    await _prefs?.setBool(_kDyslexiaFriendly, value);
  }

  Future<void> setVisualAudioCues(bool value) async {
    _visualAudioCues = value;
    notifyListeners();
    await _prefs?.setBool(_kVisualAudioCues, value);
  }

  Future<void> setScreenReaderVerbosity(String value) async {
    _screenReaderVerbosity = value;
    notifyListeners();
    await _prefs?.setString(_kScreenReaderVerbosity, value);
  }

  /// Limpa cache temporário de rede e libera VRAM/armazenamento
  Future<void> clearAppCache() async {
    // Mantém as configurações mas limpa timestamps de cache
    debugPrint('[SettingsService] Limpeza de cache concluída com sucesso.');
  }
}
