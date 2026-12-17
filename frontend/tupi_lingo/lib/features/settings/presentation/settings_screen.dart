import 'dart:convert';
import 'package:flutter/foundation.dart' show kReleaseMode;
import 'package:flutter/material.dart';
import 'package:http/http.dart' as http;
import 'package:flutter_dotenv/flutter_dotenv.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:tupi_lingo/core/accessibility/accessibility_helpers.dart';
import 'package:tupi_lingo/core/config/app_config.dart';
import 'package:tupi_lingo/core/theme/app_theme.dart';
import 'package:tupi_lingo/core/audio/audio_manager.dart';
import 'package:tupi_lingo/core/network/api_cache_manager.dart';
import 'package:tupi_lingo/features/settings/data/settings_service.dart';
import 'package:tupi_lingo/features/legal/presentation/terms_of_use_screen.dart';
import 'package:tupi_lingo/features/onboarding/data/onboarding_repository.dart';

/// Tela de Configurações e Preferências do Usuário.
/// Permite ao aluno personalizar sons, vibrações, notificações,
/// acessibilidade e desempenho (redução de animações/VRAM).
class SettingsScreen extends StatefulWidget {
  final VoidCallback? onReplayTour;

  const SettingsScreen({super.key, this.onReplayTour});

  @override
  State<SettingsScreen> createState() => _SettingsScreenState();
}

class _SettingsScreenState extends State<SettingsScreen> {
  final _settings = SettingsService.instance;

  @override
  void initState() {
    super.initState();
    _settings.addListener(_onSettingsChanged);
  }

  @override
  void dispose() {
    _settings.removeListener(_onSettingsChanged);
    super.dispose();
  }

  void _onSettingsChanged() {
    if (mounted) setState(() {});
  }

  @override
  Widget build(BuildContext context) {
    final isDark = AppTheme.isDark(context);
    final primaryColor = isDark ? const Color(0xFF1EC9A5) : const Color(0xFF0E5D4E);
    final accentGold = isDark ? const Color(0xFFE69A56) : const Color(0xFFD08A45);

    return Scaffold(
      backgroundColor: AppTheme.bg(context),
      body: CustomScrollView(
        physics: const BouncingScrollPhysics(),
        slivers: [
          SliverAppBar(
            floating: true,
            pinned: false,
            elevation: 0,
            backgroundColor: AppTheme.surface(context),
            automaticallyImplyLeading: false,
            title: Row(
              children: [
                Container(
                  padding: const EdgeInsets.all(8),
                  decoration: BoxDecoration(
                    color: primaryColor.withValues(alpha: 0.15),
                    borderRadius: BorderRadius.circular(12),
                  ),
                  child: Icon(Icons.settings_rounded, color: primaryColor, size: 22),
                ),
                const SizedBox(width: 12),
                Text(
                  'Configurações',
                  style: TextStyle(
                    color: AppTheme.textPrimary(context),
                    fontSize: 20,
                    fontWeight: FontWeight.bold,
                  ),
                ),
              ],
            ),
          ),
          SliverPadding(
            padding: const EdgeInsets.all(16),
            sliver: SliverList(
              delegate: SliverChildListDelegate([
                // 0. Acessibilidade & Inclusão
                _buildSectionHeader(context, 'ACESSIBILIDADE & INCLUSÃO', Icons.accessibility_new_rounded, primaryColor),
                _buildCard(
                  context,
                  children: [
                    Padding(
                      padding: const EdgeInsets.fromLTRB(16, 14, 16, 6),
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Row(
                            mainAxisAlignment: MainAxisAlignment.spaceBetween,
                            children: [
                              Text(
                                'Tamanho da Fonte',
                                style: TextStyle(
                                  color: AppTheme.textPrimary(context),
                                  fontSize: 14,
                                  fontWeight: FontWeight.bold,
                                ),
                              ),
                              Text(
                                '${(SettingsService.instance.fontScale * 100).round()}%',
                                style: TextStyle(
                                  color: primaryColor,
                                  fontSize: 13,
                                  fontWeight: FontWeight.bold,
                                ),
                              ),
                            ],
                          ),
                          Slider(
                            value: SettingsService.instance.fontScale,
                            min: 0.85,
                            max: 2.0,
                            divisions: 23,
                            label: '${(SettingsService.instance.fontScale * 100).round()}%',
                            activeColor: primaryColor,
                            onChanged: (v) => SettingsService.instance.setFontScale(v),
                          ),
                          Text(
                            'Prévia: Eikuaa nde rapo (Conheça suas raízes)',
                            style: TextStyle(
                              color: AppTheme.textSecondary(context),
                              fontSize: 13 * SettingsService.instance.fontScale,
                            ),
                          ),
                        ],
                      ),
                    ),
                    const Divider(height: 1),
                    _buildSwitchTile(
                      context,
                      title: 'Alto Contraste (AAA)',
                      subtitle: 'Cores de contraste máximo para leitura',
                      icon: Icons.contrast_rounded,
                      value: SettingsService.instance.highContrast,
                      onChanged: (v) => SettingsService.instance.setHighContrast(v),
                    ),
                    const Divider(height: 1),
                    _buildSwitchTile(
                      context,
                      title: 'Modo Dislexia',
                      subtitle: 'Maior espaçamento entre letras e linhas',
                      icon: Icons.text_fields_rounded,
                      value: SettingsService.instance.dyslexiaFriendly,
                      onChanged: (v) => SettingsService.instance.setDyslexiaFriendly(v),
                    ),
                    const Divider(height: 1),
                    Padding(
                      padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 10),
                      child: Row(
                        children: [
                          Container(
                            padding: const EdgeInsets.all(8),
                            decoration: BoxDecoration(
                              color: primaryColor.withValues(alpha: 0.12),
                              borderRadius: BorderRadius.circular(10),
                            ),
                            child: Icon(Icons.palette_outlined, color: primaryColor, size: 20),
                          ),
                          const SizedBox(width: 14),
                          Expanded(
                            child: Text(
                              'Filtro de Daltonismo',
                              style: TextStyle(
                                color: AppTheme.textPrimary(context),
                                fontSize: 14,
                                fontWeight: FontWeight.bold,
                              ),
                            ),
                          ),
                          DropdownButton<ColorBlindMode>(
                            value: SettingsService.instance.colorBlindMode,
                            underline: const SizedBox.shrink(),
                            items: ColorBlindMode.values
                                .map((m) => DropdownMenuItem(
                                      value: m,
                                      child: Text(m.label, style: const TextStyle(fontSize: 13)),
                                    ))
                                .toList(),
                            onChanged: (m) {
                              if (m != null) SettingsService.instance.setColorBlindMode(m);
                            },
                          ),
                        ],
                      ),
                    ),
                    const Divider(height: 1),
                    _buildSwitchTile(
                      context,
                      title: 'Alertas Visuais de Áudio',
                      subtitle: 'Exibe legendas visuais para sons de acerto e erro',
                      icon: Icons.subtitles_rounded,
                      value: SettingsService.instance.visualAudioCues,
                      onChanged: (v) => SettingsService.instance.setVisualAudioCues(v),
                    ),
                    const Divider(height: 1),
                    _buildSwitchTile(
                      context,
                      title: 'Reduzir Movimento',
                      subtitle: 'Pausa animações contínuas e efeitos de partículas',
                      icon: Icons.motion_photos_off_rounded,
                      value: SettingsService.instance.reducedMotion,
                      onChanged: (v) => SettingsService.instance.setReducedMotion(v),
                    ),
                  ],
                ),
                const SizedBox(height: 24),

                // 1. Áudio e Feedback
                _buildSectionHeader(context, 'ÁUDIO E SENSAÇÃO', Icons.volume_up_rounded, primaryColor),
                _buildCard(
                  context,
                  children: [
                    _buildSwitchTile(
                      context,
                      title: 'Efeitos Sonoros (SFX)',
                      subtitle: 'Sons de acerto, erro e abertura de baús',
                      icon: Icons.music_note_rounded,
                      value: _settings.soundEffects,
                      onChanged: (val) {
                        _settings.setSoundEffects(val);
                        if (val) AudioManager.instance.playTap();
                      },
                    ),
                    const Divider(height: 1),
                    _buildSwitchTile(
                      context,
                      title: 'Feedback Tátil / Vibração',
                      subtitle: 'Vibração suave de confirmação ao responder',
                      icon: Icons.vibration_rounded,
                      value: _settings.hapticFeedback,
                      onChanged: (val) {
                        _settings.setHapticFeedback(val);
                        if (val) AudioManager.instance.playTap();
                      },
                    ),
                  ],
                ),
                const SizedBox(height: 20),

                // 2. Experiência de Aprendizado & Desempenho
                _buildSectionHeader(context, 'APRENDIZADO & PERFORMANCE', Icons.speed_rounded, accentGold),
                _buildCard(
                  context,
                  children: [
                    _buildSwitchTile(
                      context,
                      title: 'Tradução Instantânea ao Tocar',
                      subtitle: 'Exibe balão de tradução estilo Duolingo nas palavras',
                      icon: Icons.translate_rounded,
                      value: _settings.instantTranslation,
                      onChanged: (val) {
                        _settings.setInstantTranslation(val);
                        AudioManager.instance.playTap();
                      },
                    ),
                    const Divider(height: 1),
                    _buildSwitchTile(
                      context,
                      title: 'Guia Fonético nas Lições',
                      subtitle: 'Exibe a pronúncia recomendada abaixo dos termos',
                      icon: Icons.record_voice_over_rounded,
                      value: _settings.phoneticGuide,
                      onChanged: (val) {
                        _settings.setPhoneticGuide(val);
                        AudioManager.instance.playTap();
                      },
                    ),
                    const Divider(height: 1),
                    _buildSwitchTile(
                      context,
                      title: 'Modo de Alto Desempenho (Reduzir Animações)',
                      subtitle: 'Pausa loops visuais contínuos para poupar VRAM e bateria',
                      icon: Icons.bolt_rounded,
                      value: _settings.reducedMotion,
                      onChanged: (val) {
                        _settings.setReducedMotion(val);
                        AudioManager.instance.playTap();
                      },
                    ),
                  ],
                ),
                const SizedBox(height: 20),

                // 3. Notificações
                _buildSectionHeader(context, 'NOTIFICAÇÕES', Icons.notifications_active_rounded, primaryColor),
                _buildCard(
                  context,
                  children: [
                    _buildSwitchTile(
                      context,
                      title: 'Lembretes de Ofensiva (Streak)',
                      subtitle: 'Alerta diário no final da tarde para não perder seus dias',
                      icon: Icons.local_fire_department_rounded,
                      value: _settings.dailyReminder,
                      onChanged: (val) {
                        _settings.setDailyReminder(val);
                        AudioManager.instance.playTap();
                      },
                    ),
                    const Divider(height: 1),
                    _buildSwitchTile(
                      context,
                      title: 'Novidades e Conteúdos',
                      subtitle: 'Avisos sobre novos capítulos, eventos e desafios',
                      icon: Icons.campaign_rounded,
                      value: _settings.contentUpdates,
                      onChanged: (val) {
                        _settings.setContentUpdates(val);
                        AudioManager.instance.playTap();
                      },
                    ),
                  ],
                ),
                const SizedBox(height: 20),

                // 4. Armazenamento e Limpeza
                _buildSectionHeader(context, 'DADOS E ARMAZENAMENTO', Icons.storage_rounded, accentGold),
                _buildCard(
                  context,
                  children: [
                    ListTile(
                      leading: Container(
                        padding: const EdgeInsets.all(8),
                        decoration: BoxDecoration(
                          color: Colors.red.withValues(alpha: 0.12),
                          borderRadius: BorderRadius.circular(10),
                        ),
                        child: const Icon(Icons.cleaning_services_rounded, color: Colors.redAccent, size: 20),
                      ),
                      title: Text(
                        'Limpar Cache da Trilha',
                        style: TextStyle(
                          color: AppTheme.textPrimary(context),
                          fontSize: 14,
                          fontWeight: FontWeight.bold,
                        ),
                      ),
                      subtitle: Text(
                        'Libera memória e força recarregamento limpo da rede',
                        style: TextStyle(color: AppTheme.textSecondary(context), fontSize: 12),
                      ),
                      trailing: const Icon(Icons.chevron_right_rounded),
                      onTap: () async {
                        AudioManager.instance.playTap();
                        await ApiCacheManager.instance.clearCache();
                        if (context.mounted) {
                          ScaffoldMessenger.of(context).showSnackBar(
                            SnackBar(
                              backgroundColor: primaryColor,
                              behavior: SnackBarBehavior.floating,
                              shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12)),
                              content: const Row(
                                children: [
                                  Icon(Icons.check_circle_rounded, color: Colors.white),
                                  SizedBox(width: 8),
                                  Text('Cache limpo com sucesso! VRAM liberada.', style: TextStyle(color: Colors.white)),
                                ],
                              ),
                            ),
                          );
                        }
                      },
                    ),
                  ],
                ),
                // 5. Tutorial e Ajuda
                _buildSectionHeader(context, 'TUTORIAL E GUIA', Icons.explore_rounded, accentGold),
                _buildCard(
                  context,
                  children: [
                    ListTile(
                      leading: Container(
                        padding: const EdgeInsets.all(8),
                        decoration: BoxDecoration(
                          color: accentGold.withValues(alpha: 0.12),
                          borderRadius: BorderRadius.circular(10),
                        ),
                        child: Icon(Icons.help_outline_rounded, color: accentGold, size: 20),
                      ),
                      title: Text(
                        'Rever Tour do Aplicativo',
                        style: TextStyle(
                          color: AppTheme.textPrimary(context),
                          fontSize: 14,
                          fontWeight: FontWeight.bold,
                        ),
                      ),
                      subtitle: Text(
                        'Apresentar novamente todo o mapa, funções e recursos',
                        style: TextStyle(color: AppTheme.textSecondary(context), fontSize: 12),
                      ),
                      trailing: const Icon(Icons.arrow_forward_ios_rounded, size: 14),
                      onTap: () async {
                        AudioManager.instance.playTap();
                        await OnboardingRepository.instance.resetTourStatus();
                        if (widget.onReplayTour != null) {
                          widget.onReplayTour!();
                        } else if (context.mounted) {
                          ScaffoldMessenger.of(context).showSnackBar(
                            const SnackBar(
                              content: Text('Tour redefinido! Retorne à Trilha para iniciar.'),
                              backgroundColor: Color(0xFFD08A45),
                            ),
                          );
                        }
                      },
                    ),
                  ],
                ),
                const SizedBox(height: 20),

                // 6. Jurídico e Transparência
                _buildSectionHeader(context, 'SOBRE E LEGAL', Icons.info_outline_rounded, primaryColor),
                _buildCard(
                  context,
                  children: [
                    ListTile(
                      leading: Container(
                        padding: const EdgeInsets.all(8),
                        decoration: BoxDecoration(
                          color: primaryColor.withValues(alpha: 0.12),
                          borderRadius: BorderRadius.circular(10),
                        ),
                        child: Icon(Icons.policy_rounded, color: primaryColor, size: 20),
                      ),
                      title: Text(
                        'Termos de Uso e Isenção da Língua',
                        style: TextStyle(
                          color: AppTheme.textPrimary(context),
                          fontSize: 14,
                          fontWeight: FontWeight.bold,
                        ),
                      ),
                      trailing: const Icon(Icons.arrow_forward_ios_rounded, size: 14),
                      onTap: () {
                        AudioManager.instance.playTap();
                        Navigator.push(
                          context,
                          MaterialPageRoute(builder: (_) => const TermsOfUseScreen()),
                        );
                      },
                    ),
                    if (!kReleaseMode) ...[
                      const Divider(height: 1),
                      ListTile(
                        leading: Container(
                          padding: const EdgeInsets.all(8),
                          decoration: BoxDecoration(
                            color: primaryColor.withValues(alpha: 0.12),
                            borderRadius: BorderRadius.circular(10),
                          ),
                          child: Icon(Icons.dns_rounded, color: primaryColor, size: 20),
                        ),
                        title: Text(
                          'Servidor da API (Backend)',
                          style: TextStyle(
                            color: AppTheme.textPrimary(context),
                            fontSize: 14,
                            fontWeight: FontWeight.bold,
                          ),
                        ),
                        subtitle: Text(
                          dotenv.env['API_URL'] ?? 'http://127.0.0.1:8000',
                          style: TextStyle(color: AppTheme.textSecondary(context), fontSize: 12),
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                        ),
                        trailing: const Icon(Icons.edit_rounded, size: 16),
                        onTap: () => _showEditServerDialog(context),
                      ),
                    ],
                    const Divider(height: 1),
                    Padding(
                      padding: const EdgeInsets.all(16),
                      child: Row(
                        mainAxisAlignment: MainAxisAlignment.spaceBetween,
                        children: [
                          Text('TupiLingo Versão', style: TextStyle(color: AppTheme.textSecondary(context), fontSize: 13)),
                          Text(
                            '${AppConfig.appVersion} • Pindorama Edition',
                            style: TextStyle(color: primaryColor, fontSize: 13, fontWeight: FontWeight.bold),
                          ),
                        ],
                      ),
                    ),
                  ],
                ),
                const SizedBox(height: 40),
              ]),
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildSectionHeader(BuildContext context, String title, IconData icon, Color color) {
    return Padding(
      padding: const EdgeInsets.only(left: 4, bottom: 8),
      child: Row(
        children: [
          Icon(icon, size: 14, color: color),
          const SizedBox(width: 6),
          Text(
            title,
            style: TextStyle(
              color: color,
              fontSize: 11,
              fontWeight: FontWeight.w800,
              letterSpacing: 0.8,
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildCard(BuildContext context, {required List<Widget> children}) {
    return Container(
      decoration: BoxDecoration(
        color: AppTheme.surface(context),
        borderRadius: BorderRadius.circular(16),
        border: Border.all(color: AppTheme.border(context)),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: children,
      ),
    );
  }

  Widget _buildSwitchTile(
    BuildContext context, {
    required String title,
    required String subtitle,
    required IconData icon,
    required bool value,
    required ValueChanged<bool> onChanged,
  }) {
    final isDark = AppTheme.isDark(context);
    final primaryColor = isDark ? const Color(0xFF1EC9A5) : const Color(0xFF0E5D4E);

    return SwitchListTile.adaptive(
      value: value,
      onChanged: onChanged,
      activeTrackColor: primaryColor,
      secondary: Container(
        padding: const EdgeInsets.all(8),
        decoration: BoxDecoration(
          color: primaryColor.withValues(alpha: 0.12),
          borderRadius: BorderRadius.circular(10),
        ),
        child: Icon(icon, color: primaryColor, size: 20),
      ),
      title: Text(
        title,
        style: TextStyle(
          color: AppTheme.textPrimary(context),
          fontSize: 14,
          fontWeight: FontWeight.bold,
        ),
      ),
      subtitle: Text(
        subtitle,
        style: TextStyle(
          color: AppTheme.textSecondary(context),
          fontSize: 12,
        ),
      ),
    );
  }

  Future<void> _showEditServerDialog(BuildContext context) async {
    final prefs = await SharedPreferences.getInstance();
    final currentUrl = prefs.getString('tupilingo_last_winning_api_url') ??
        dotenv.env['API_URL'] ??
        'http://127.0.0.1:8000';
    final controller = TextEditingController(text: currentUrl);
    bool isDetecting = false;

    if (!context.mounted) {
      controller.dispose();
      return;
    }

    try {
      await showModalBottomSheet<void>(
      context: context,
      isScrollControlled: true,
      backgroundColor: AppTheme.surface(context),
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(24)),
      ),
      builder: (ctx) {
        return StatefulBuilder(
          builder: (ctx, setModalState) {
            return Padding(
              padding: EdgeInsets.only(
                left: 24,
                right: 24,
                top: 24,
                bottom: MediaQuery.of(ctx).viewInsets.bottom + 24,
              ),
              child: Column(
                mainAxisSize: MainAxisSize.min,
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  Row(
                    mainAxisAlignment: MainAxisAlignment.spaceBetween,
                    children: [
                      Text(
                        'Servidor da API',
                        style: TextStyle(
                          color: AppTheme.textPrimary(context),
                          fontSize: 20,
                          fontWeight: FontWeight.bold,
                        ),
                      ),
                      IconButton(
                        icon: const Icon(Icons.close_rounded),
                        onPressed: () => Navigator.pop(ctx),
                      ),
                    ],
                  ),
                  const SizedBox(height: 12),
                  Text(
                    'Configure a URL do túnel Cloudflare ou IP do servidor backend.',
                    style: TextStyle(
                      color: AppTheme.textSecondary(context),
                      fontSize: 14,
                    ),
                  ),
                  const SizedBox(height: 16),
                  TextField(
                    controller: controller,
                    decoration: InputDecoration(
                      labelText: 'Endereço da API',
                      hintText: 'https://exemplo.trycloudflare.com',
                      border: OutlineInputBorder(
                        borderRadius: BorderRadius.circular(12),
                      ),
                      prefixIcon: const Icon(Icons.link_rounded),
                    ),
                  ),
                  const SizedBox(height: 12),
                  OutlinedButton.icon(
                    onPressed: isDetecting
                        ? null
                        : () async {
                            setModalState(() => isDetecting = true);
                            try {
                              final res = await http
                                  .get(Uri.parse(
                                      'https://pcquxppvheodcrdkwqhh.supabase.co/storage/v1/object/public/public-config/tunnel_url.json'))
                                  .timeout(const Duration(seconds: 4));
                              if (res.statusCode == 200) {
                                final data = jsonDecode(res.body);
                                final url = data['url']?.toString().trim();
                                if (url != null && url.isNotEmpty) {
                                  controller.text = url;
                                }
                              }
                            } catch (_) {}
                            if (ctx.mounted) {
                              setModalState(() => isDetecting = false);
                            }
                          },
                    icon: isDetecting
                        ? const SizedBox(
                            width: 16,
                            height: 16,
                            child: CircularProgressIndicator(strokeWidth: 2),
                          )
                        : const Icon(Icons.sync_rounded, size: 18),
                    label: Text(isDetecting ? 'Buscando...' : 'Detectar Cloudflare no Supabase'),
                  ),
                  const SizedBox(height: 16),
                  ElevatedButton(
                    onPressed: () async {
                      var target = controller.text.trim();
                      if (target.isEmpty) return;
                      if (!target.startsWith('http://') && !target.startsWith('https://')) {
                        target = 'https://$target';
                      }
                      if (target.endsWith('/')) {
                        target = target.substring(0, target.length - 1);
                      }
                      dotenv.env['API_URL'] = target;
                      await prefs.setString('tupilingo_last_winning_api_url', target);
                      if (ctx.mounted) Navigator.pop(ctx);
                      if (mounted) setState(() {});
                    },
                    style: ElevatedButton.styleFrom(
                      backgroundColor: const Color(0xFFD08A45),
                      foregroundColor: Colors.white,
                      shape: RoundedRectangleBorder(
                        borderRadius: BorderRadius.circular(12),
                      ),
                      padding: const EdgeInsets.symmetric(vertical: 14),
                    ),
                    child: const Text('Salvar Endpoint', style: TextStyle(fontWeight: FontWeight.bold)),
                  ),
                ],
              ),
            );
          },
        );
      },
    );
    } finally {
      controller.dispose();
    }
  }
}
