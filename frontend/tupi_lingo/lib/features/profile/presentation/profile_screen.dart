import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter_dotenv/flutter_dotenv.dart';
import 'package:supabase_flutter/supabase_flutter.dart';
import '../../../../core/network/api_client.dart';

import 'widgets/nivel_gauge.dart';
import 'widgets/xp_progress_bar.dart';
import 'widgets/streak_card.dart';
import 'widgets/performance_chart.dart';
import 'widgets/recent_lessons_list.dart';
import 'widgets/achievement_gallery.dart';
import '../../../../core/state/app_progression_notifier.dart';
import '../../../../core/theme/app_theme.dart';
import '../../feature_flags/application/providers/feature_flag_provider.dart';
import '../../feature_flags/domain/entities/flag_ids.dart';
import '../../legal/presentation/terms_of_use_screen.dart';
import '../../../../core/widgets/user_avatar_widget.dart';
import '../../store/services/store_service.dart';
import '../../store/presentation/store_screen.dart';

class ProfileScreen extends StatefulWidget {
  const ProfileScreen({super.key});

  @override
  State<ProfileScreen> createState() => _ProfileScreenState();
}

class _ProfileScreenState extends State<ProfileScreen> {
  bool _isLoading = true;
  String? _errorMessage;

  // Armazena nível em memória para detectar promoção durante a sessão
  static final Map<String, int> _previousLevelByUser = {};

  Map<String, dynamic>? _profileData;
  List<Map<String, dynamic>> _historicoLicoes = [];
  List<Map<String, dynamic>> _desempenhoCapitulo = [];
  List<Map<String, dynamic>> _achievementsDesbloqueadas = [];
  List<Map<String, dynamic>> _achievementsBloqueadas = [];

  @override
  void initState() {
    super.initState();
    _fetchProfile();
    AppProgressionNotifier.instance.addListener(_onProgressionUpdated);
  }

  @override
  void dispose() {
    AppProgressionNotifier.instance.removeListener(_onProgressionUpdated);
    super.dispose();
  }

  void _onProgressionUpdated() {
    if (mounted) {
      _fetchProfile();
    }
  }

  Future<void> _openStoreFromProfile() async {
    final balance = StoreService.instance.cachedConchas;
    FocusManager.instance.primaryFocus?.unfocus();
    ScaffoldMessenger.of(context).clearSnackBars();

    await Navigator.of(context, rootNavigator: true).push<int>(
      MaterialPageRoute(
        builder: (_) => StoreScreen(initialConchas: balance),
      ),
    );

    if (!mounted) return;
    try {
      await _fetchProfile();
    } catch (e) {
      debugPrint('[ProfileScreen] Erro ao sincronizar dados pós-loja: $e');
    } finally {
      if (mounted && _isLoading) {
        setState(() {
          _isLoading = false;
        });
      }
    }
  }

  Future<void> _fetchProfile() async {
    if (!mounted) return;
    setState(() {
      _isLoading = true;
      _errorMessage = null;
    });

    try {
      final session = Supabase.instance.client.auth.currentSession;
      if (session == null) {
        if (mounted) {
          setState(() {
            _errorMessage = 'Sessão não encontrada. Por favor, faça login novamente.';
          });
        }
        return;
      }

      // Renovação proativa da sessão caso o usuário tenha permanecido muito tempo na tela de trilhas
      if (session.isExpired) {
        try {
          await Supabase.instance.client.auth.refreshSession();
        } catch (_) {}
      }

      final baseUrl = dotenv.env['API_URL'] ?? 'http://127.0.0.1:8000';
      final response = await ApiClient.get('$baseUrl/api/v1/auth/profile');

      if (!mounted) return;

      if (response.statusCode == 200) {
        final dynamic data = jsonDecode(utf8.decode(response.bodyBytes));
        if (data is Map<String, dynamic> && data['success'] == true) {
          final profile = data['profile'] as Map<String, dynamic>? ?? {};
          final historico = (data['historico_licoes'] as List<dynamic>? ?? [])
              .map((e) => Map<String, dynamic>.from(e as Map))
              .toList();
          final desempenho = (data['desempenho_por_capitulo'] as List<dynamic>? ?? [])
              .map((e) => Map<String, dynamic>.from(e as Map))
              .toList();
          final unlocked = (data['achievements'] as List<dynamic>? ?? [])
              .map((e) => Map<String, dynamic>.from(e as Map))
              .toList();
          final locked = (data['achievements_bloqueadas'] as List<dynamic>? ?? [])
              .map((e) => Map<String, dynamic>.from(e as Map))
              .toList();

          final currentLevel = (profile['nivel_atual'] as num?)?.toInt() ?? 1;
          final userId = Supabase.instance.client.auth.currentUser?.id ?? 'guest';
          final previousLevel = _previousLevelByUser[userId];

          // Celebração motivacional de subida de nível
          if (previousLevel != null && currentLevel > previousLevel) {
            WidgetsBinding.instance.addPostFrameCallback((_) {
              if (mounted) {
                _showLevelUpCelebration(currentLevel);
              }
            });
          }
          _previousLevelByUser[userId] = currentLevel;

          if (mounted) {
            setState(() {
              _profileData = profile;
              _historicoLicoes = historico;
              _desempenhoCapitulo = desempenho;
              _achievementsDesbloqueadas = unlocked;
              _achievementsBloqueadas = locked;
            });
          }
          return;
        }
      }

      if (mounted) {
        setState(() {
          _errorMessage = 'Falha ao carregar perfil (Status ${response.statusCode})';
        });
      }
    } on SessionExpiredException catch (e) {
      if (mounted) {
        setState(() {
          _errorMessage = e.message;
        });
      }
    } catch (e) {
      if (mounted) {
        setState(() {
          _errorMessage = 'Erro de conexão: $e';
        });
      }
    } finally {
      if (mounted) {
        setState(() {
          _isLoading = false;
        });
      }
    }
  }

  void _showLevelUpCelebration(int novoNivel) {
    if (!mounted) return;
    showDialog(
      context: context,
      builder: (context) => AlertDialog(
        backgroundColor: Colors.white,
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(24)),
        content: SingleChildScrollView(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              const Text('🎉', style: TextStyle(fontSize: 48)),
              const SizedBox(height: 12),
              const Text(
                'SUBIDA DE NÍVEL!',
                style: TextStyle(
                  color: Color(0xFFD08A45),
                  fontSize: 18,
                  fontWeight: FontWeight.w900,
                  letterSpacing: 1.2,
                ),
              ),
              const SizedBox(height: 6),
              Text(
                'Parabéns! Sua precisão nas últimas lições elevou seu nível real para $novoNivel.',
                textAlign: TextAlign.center,
                style: const TextStyle(
                  color: Color(0xFF1F2937),
                  fontSize: 14,
                  height: 1.3,
                ),
              ),
              const SizedBox(height: 20),
              ElevatedButton(
                onPressed: () => Navigator.pop(context),
                style: ElevatedButton.styleFrom(
                  backgroundColor: const Color(0xFF0E5D4E),
                  padding: const EdgeInsets.symmetric(horizontal: 24, vertical: 12),
                  shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(14)),
                ),
                child: const Text('Continuar Rumo à Mestria', style: TextStyle(color: Colors.white)),
              ),
            ],
          ),
        ),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    if (_isLoading) {
      return const Center(
        child: CircularProgressIndicator(color: Color(0xFFD08A45)),
      );
    }

    if (_errorMessage != null) {
      return Center(
        child: Padding(
          padding: const EdgeInsets.all(24),
          child: Column(
            mainAxisAlignment: MainAxisAlignment.center,
            children: [
              const Icon(Icons.error_outline_rounded, color: Color(0xFFD08A45), size: 48),
              const SizedBox(height: 12),
              Text(
                _errorMessage!,
                textAlign: TextAlign.center,
                style: const TextStyle(color: Color(0xFF565D6D), fontSize: 13),
              ),
              const SizedBox(height: 16),
              ElevatedButton(
                onPressed: _fetchProfile,
                style: ElevatedButton.styleFrom(backgroundColor: const Color(0xFF0E5D4E)),
                child: const Text('Tentar Novamente', style: TextStyle(color: Colors.white)),
              ),
            ],
          ),
        ),
      );
    }

    final profile = _profileData ?? {};
    final userName = (profile['name'] as String?) ?? 'Guerreiro(a)';
    final userEmail = (profile['email'] as String?) ?? '';
    final xpTotal = (profile['xp_total'] as num?)?.toInt() ?? 0;
    final nivelAtual = (profile['nivel_atual'] as num?)?.toInt() ?? 1;
    final diasOfensiva = (profile['dias_ofensiva'] as num?)?.toInt() ?? 0;
    final maiorStreak = (profile['maior_streak'] as num?)?.toInt() ?? diasOfensiva;
    final variante = profile['variante_ativa'] as Map<String, dynamic>?;
    final varianteNome = variante != null ? (variante['nome']?.toString() ?? 'Tupi Antigo') : 'Tupi Antigo';

    return Center(
      child: ConstrainedBox(
        constraints: const BoxConstraints(maxWidth: 540),
        child: RefreshIndicator(
          onRefresh: _fetchProfile,
          color: const Color(0xFFD08A45),
          child: ListView(
            padding: const EdgeInsets.fromLTRB(16, 16, 16, 100),
            children: [
              // 1. Header do Usuário
              _buildUserHeader(userName, userEmail, varianteNome),
              const SizedBox(height: 16),

              // 2. Gauge de Nível Real (Calibração Backend TRI)
              NivelGauge(nivel: nivelAtual),
              const SizedBox(height: 16),

              // 3. Fogo da Ofensiva
              StreakCard(streakDays: diasOfensiva, maiorStreak: maiorStreak),
              const SizedBox(height: 16),

              // 4. Barra de Progresso de XP
              XpProgressBar(xpTotal: xpTotal),
              const SizedBox(height: 16),

              // 5. Desempenho por Capítulo (RF04)
              PerformanceChart(desempenho: _desempenhoCapitulo),
              const SizedBox(height: 16),

              // 6. Últimas Lições (RF04)
              RecentLessonsList(historico: _historicoLicoes),
              const SizedBox(height: 16),

              // 7. Galeria de Conquistas (RF10)
              AchievementGallery(
                unlockedAchievements: _achievementsDesbloqueadas,
                lockedAchievements: _achievementsBloqueadas,
              ),
              const SizedBox(height: 16),

              // 8. Seletor de Tema Ancestral (Claro / Escuro / Auto)
              _buildThemeSelectorCard(context),
              const SizedBox(height: 16),

              // 9. Termos de Uso e Política de Privacidade
              _buildLegalTermsCard(context),
              const SizedBox(height: 24),

              // 10. Botão de Logout
              OutlinedButton.icon(
                onPressed: () async {
                  _previousLevelByUser.clear();
                  await Supabase.instance.client.auth.signOut();
                  if (context.mounted) {
                    Navigator.pushReplacementNamed(context, '/welcome');
                  }
                },
                icon: const Icon(Icons.logout_rounded, color: Color(0xFFD32F2F)),
                label: const Text('Sair da Conta', style: TextStyle(color: Color(0xFFD32F2F), fontWeight: FontWeight.bold)),
                style: OutlinedButton.styleFrom(
                  side: BorderSide(color: const Color(0xFFD32F2F).withValues(alpha: 0.5)),
                  padding: const EdgeInsets.symmetric(vertical: 14),
                  shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16)),
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }

  Widget _buildThemeSelectorCard(BuildContext context) {
    final bool isCustomThemesEnabled = featureFlagRepositoryInstance.isEnabled(FlagIds.customThemesEnabled);
    final isDark = AppTheme.isDark(context);
    final currentMode = ThemeNotifier.instance.value;

    if (!isCustomThemesEnabled) {
      return Container(
        padding: const EdgeInsets.all(18),
        decoration: BoxDecoration(
          color: AppTheme.surface(context),
          borderRadius: BorderRadius.circular(24),
          border: Border.all(color: const Color(0xFFEF4444).withValues(alpha: 0.35)),
        ),
        child: Row(
          children: [
            Container(
              padding: const EdgeInsets.all(10),
              decoration: BoxDecoration(
                color: const Color(0xFFEF4444).withValues(alpha: 0.12),
                shape: BoxShape.circle,
              ),
              child: const Icon(Icons.lock_rounded, color: Color(0xFFEF4444), size: 20),
            ),
            const SizedBox(width: 12),
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    'Temas Personalizados Desativados',
                    style: TextStyle(
                      color: AppTheme.textPrimary(context),
                      fontSize: 13,
                      fontWeight: FontWeight.bold,
                    ),
                  ),
                  const SizedBox(height: 2),
                  Text(
                    'O desenvolvedor com acesso de enclave desativou a personalização de temas. O padrão ancestral está ativo.',
                    style: TextStyle(color: AppTheme.textSecondary(context), fontSize: 11),
                  ),
                ],
              ),
            ),
          ],
        ),
      );
    }

    return Container(
      padding: const EdgeInsets.all(18),
      decoration: BoxDecoration(
        color: AppTheme.surface(context),
        borderRadius: BorderRadius.circular(24),
        border: Border.all(color: AppTheme.border(context)),
        boxShadow: [
          BoxShadow(
            color: Colors.black.withValues(alpha: isDark ? 0.25 : 0.03),
            blurRadius: 10,
            offset: const Offset(0, 3),
          ),
        ],
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              const SizedBox(width: 12),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      'Aparência Ancestral (Tema)',
                      style: TextStyle(
                        color: AppTheme.textPrimary(context),
                        fontSize: 15,
                        fontWeight: FontWeight.bold,
                      ),
                    ),
                    const SizedBox(height: 2),
                    Text(
                      isDark ? 'Noite na Selva (Modo Escuro)' : 'Areia Sagrada (Modo Claro)',
                      style: TextStyle(
                        color: AppTheme.textSecondary(context),
                        fontSize: 12,
                      ),
                    ),
                  ],
                ),
              ),
            ],
          ),
          const SizedBox(height: 14),
          Row(
            children: [
              _buildThemeOption(
                context,
                title: 'Areia',
                icon: Icons.wb_sunny_rounded,
                selected: currentMode == ThemeMode.light,
                onTap: () => ThemeNotifier.instance.setThemeMode(ThemeMode.light),
              ),
              const SizedBox(width: 8),
              _buildThemeOption(
                context,
                title: 'Noite',
                icon: Icons.nightlight_round,
                selected: currentMode == ThemeMode.dark,
                onTap: () => ThemeNotifier.instance.setThemeMode(ThemeMode.dark),
              ),
              const SizedBox(width: 8),
              _buildThemeOption(
                context,
                title: 'Auto',
                icon: Icons.brightness_auto_rounded,
                selected: currentMode == ThemeMode.system,
                onTap: () => ThemeNotifier.instance.setThemeMode(ThemeMode.system),
              ),
            ],
          ),
        ],
      ),
    );
  }

  Widget _buildThemeOption(
    BuildContext context, {
    required String title,
    required IconData icon,
    required bool selected,
    required VoidCallback onTap,
  }) {
    final isDark = AppTheme.isDark(context);
    final activeColor = isDark ? const Color(0xFF1EC9A5) : const Color(0xFFD08A45);

    return Expanded(
      child: InkWell(
        onTap: onTap,
        borderRadius: BorderRadius.circular(14),
        child: AnimatedContainer(
          duration: const Duration(milliseconds: 200),
          padding: const EdgeInsets.symmetric(vertical: 10),
          decoration: BoxDecoration(
            color: selected
                ? activeColor.withValues(alpha: 0.15)
                : AppTheme.surfaceSubtle(context),
            borderRadius: BorderRadius.circular(14),
            border: Border.all(
              color: selected ? activeColor : AppTheme.border(context),
              width: selected ? 2 : 1,
            ),
          ),
          child: Row(
            mainAxisAlignment: MainAxisAlignment.center,
            children: [
              Icon(
                icon,
                size: 16,
                color: selected ? activeColor : AppTheme.textSecondary(context),
              ),
              const SizedBox(width: 6),
              Text(
                title,
                style: TextStyle(
                  color: selected ? activeColor : AppTheme.textSecondary(context),
                  fontSize: 12,
                  fontWeight: selected ? FontWeight.bold : FontWeight.w500,
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }

  Widget _buildLegalTermsCard(BuildContext context) {
    return Container(
      decoration: BoxDecoration(
        color: AppTheme.surface(context),
        borderRadius: BorderRadius.circular(20),
        border: Border.all(color: AppTheme.border(context)),
      ),
      child: ListTile(
        contentPadding: const EdgeInsets.symmetric(horizontal: 16, vertical: 4),
        leading: Container(
          padding: const EdgeInsets.all(8),
          decoration: BoxDecoration(
            color: const Color(0xFFD08A45).withValues(alpha: 0.15),
            borderRadius: BorderRadius.circular(10),
          ),
          child: const Icon(Icons.policy_outlined, color: Color(0xFFD08A45), size: 20),
        ),
        title: const Text(
          'Termos de Uso & Isenção Legal',
          style: TextStyle(fontWeight: FontWeight.bold, fontSize: 14),
        ),
        subtitle: const Text(
          'Direitos culturais, isenção filológica e LGPD',
          style: TextStyle(fontSize: 12),
        ),
        trailing: const Icon(Icons.chevron_right, size: 20),
        onTap: () {
          Navigator.of(context).push(
            MaterialPageRoute(
              builder: (ctx) => const TermsOfUseScreen(),
            ),
          );
        },
      ),
    );
  }

  Widget _buildUserHeader(String name, String email, String varianteNome) {
    final isDark = AppTheme.isDark(context);
    return Container(
      padding: const EdgeInsets.all(20),
      decoration: BoxDecoration(
        color: AppTheme.surface(context),
        borderRadius: BorderRadius.circular(24),
        border: Border.all(color: AppTheme.border(context)),
        boxShadow: [
          BoxShadow(
            color: Colors.black.withValues(alpha: isDark ? 0.25 : 0.03),
            blurRadius: 10,
            offset: const Offset(0, 3),
          ),
        ],
      ),
      child: Row(
        children: [
          UserAvatarWidget(
            userName: name,
            size: 68,
            showEditBadge: true,
            onTap: _openStoreFromProfile,
          ),
          const SizedBox(width: 16),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  name,
                  style: TextStyle(
                    color: AppTheme.textPrimary(context),
                    fontSize: 18,
                    fontWeight: FontWeight.bold,
                  ),
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                ),
                const SizedBox(height: 2),
                Text(
                  email,
                  style: TextStyle(color: AppTheme.textSecondary(context), fontSize: 12),
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                ),
                const SizedBox(height: 6),
                Wrap(
                  spacing: 6,
                  runSpacing: 4,
                  children: [
                    Container(
                      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
                      decoration: BoxDecoration(
                        color: (isDark ? const Color(0xFF1EC9A5) : const Color(0xFF0E5D4E)).withValues(alpha: 0.15),
                        borderRadius: BorderRadius.circular(8),
                      ),
                      child: Text(
                        'Variante: $varianteNome',
                        style: TextStyle(
                          color: isDark ? const Color(0xFF1EC9A5) : const Color(0xFF0E5D4E),
                          fontSize: 11,
                          fontWeight: FontWeight.bold,
                        ),
                      ),
                    ),
                    ValueListenableBuilder<Map<String, String>>(
                      valueListenable: StoreService.equippedCosmeticsNotifier,
                      builder: (context, equippedMap, _) {
                        final avatarId = equippedMap['avatar'] ?? 'avatar_arara';
                        final frameId = equippedMap['frame'] ?? 'frame_madeira';
                        final avatarCfg = AvatarCosmeticConfig.catalog[avatarId];
                        final frameCfg = FrameCosmeticConfig.catalog[frameId];
                        final label = '${avatarCfg?.icon ?? '👤'} ${avatarCfg?.label ?? 'Avatar'} • ${frameCfg?.icon ?? '🪵'}';
                        return InkWell(
                          onTap: _openStoreFromProfile,
                          borderRadius: BorderRadius.circular(8),
                          child: Container(
                            padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
                            decoration: BoxDecoration(
                              color: const Color(0xFFD08A45).withValues(alpha: 0.15),
                              borderRadius: BorderRadius.circular(8),
                            ),
                            child: Row(
                              mainAxisSize: MainAxisSize.min,
                              children: [
                                Text(
                                  label,
                                  style: const TextStyle(
                                    color: Color(0xFFD08A45),
                                    fontSize: 11,
                                    fontWeight: FontWeight.bold,
                                  ),
                                ),
                                const SizedBox(width: 4),
                                const Icon(Icons.palette_outlined, size: 12, color: Color(0xFFD08A45)),
                              ],
                            ),
                          ),
                        );
                      },
                    ),
                  ],
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }
}
