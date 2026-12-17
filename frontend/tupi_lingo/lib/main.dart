import 'package:flutter/material.dart';
import 'package:flutter/semantics.dart';
import 'package:flutter/services.dart';
import 'package:flutter/foundation.dart' show kDebugMode, kIsWeb, kReleaseMode;
import 'package:flutter_localizations/flutter_localizations.dart';
import 'package:tupi_lingo/core/accessibility/accessibility_helpers.dart';
import 'package:flutter_web_plugins/url_strategy.dart';
import 'package:supabase_flutter/supabase_flutter.dart';
import 'package:tupi_lingo/features/home/presentation/home.dart';
import 'package:tupi_lingo/features/auth/presentation/login.dart';
import 'dart:async';
import 'dart:convert';
import 'package:http/http.dart' as http;
import 'package:tupi_lingo/features/auth/presentation/register.dart';
import 'package:tupi_lingo/features/assessment/presentation/teste.dart';
import 'package:flutter_dotenv/flutter_dotenv.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:tupi_lingo/core/config/app_config.dart';
import 'package:tupi_lingo/core/theme/app_theme.dart';
import 'package:tupi_lingo/core/logging/app_logger.dart';
import 'package:tupi_lingo/features/admin/presentation/platform_suite/platform_suite_shell.dart';
import 'package:tupi_lingo/features/store/services/store_service.dart';
import 'package:tupi_lingo/features/legal/data/legal_consent_service.dart';
import 'package:tupi_lingo/features/settings/data/settings_service.dart';
import 'package:tupi_lingo/core/audio/audio_manager.dart';
import 'package:tupi_lingo/core/network/api_cache_manager.dart';
import 'package:tupi_lingo/features/dashboard/data/repositories/dashboard_repository_impl.dart';
import 'package:tupi_lingo/core/security/developer_enclave_session.dart';
import 'package:tupi_lingo/core/security/session_manager.dart';
import 'package:tupi_lingo/core/security/security_guard.dart';
import 'package:tupi_lingo/core/state/app_progression_notifier.dart';
import 'package:tupi_lingo/features/onboarding/presentation/intro_flow_screen.dart';

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();

  // Configura estratégia de URL: no GitHub Pages (hospedagem estática),
  // usa hash strategy para navegação e recarregamento (F5) 100% livres de 404.
  if (kIsWeb) {
    SemanticsBinding.instance.ensureSemantics();
    if (Uri.base.host.contains('github.io') || Uri.base.path.contains('/TupiLingo-Project/app')) {
      setUrlStrategy(null);
    } else {
      usePathUrlStrategy();
    }
  }

  // Preferências locais e variáveis de ambiente
  final prefs = await SharedPreferences.getInstance();

  if (kIsWeb) {
    const sbUrl = String.fromEnvironment('SUPABASE_URL', defaultValue: 'https://pcquxppvheodcrdkwqhh.supabase.co');
    const sbKey = String.fromEnvironment('SUPABASE_ANON_KEY', defaultValue: 'sb_publishable_CNWsdFyrid-nuCdzaiD9NQ_KUyKQTms');
    const envApiUrl = String.fromEnvironment('API_URL', defaultValue: 'https://tupilingo-backend.vercel.app');
    final isHttps = Uri.base.scheme == 'https';
    final apiUrl = envApiUrl.isNotEmpty
        ? envApiUrl
        : (isHttps ? 'https://tupilingo-backend.vercel.app' : 'http://127.0.0.1:8000');
    dotenv.loadFromString(envString: '''
SUPABASE_URL=$sbUrl
SUPABASE_ANON_KEY=$sbKey
API_URL=$apiUrl
''');
  } else {
    try {
      await dotenv.load(fileName: ".env");
    } catch (_) {
      dotenv.loadFromString(envString: '''
SUPABASE_URL=${const String.fromEnvironment('SUPABASE_URL')}
SUPABASE_ANON_KEY=${const String.fromEnvironment('SUPABASE_ANON_KEY')}
API_URL=${const String.fromEnvironment('API_URL')}
''');
    }
  }

  // Carrega endpoint vencedor do cache local para ambas as plataformas (Web e Mobile)
  final rawCachedUrl = prefs.getString('tupilingo_last_winning_api_url')?.trim();
  const envApiUrl = String.fromEnvironment('API_URL');
  final isHttpsWeb = kIsWeb && Uri.base.scheme == 'https';
  final cachedWinningUrl = (isHttpsWeb && rawCachedUrl != null && !rawCachedUrl.startsWith('https://'))
      ? null
      : rawCachedUrl;

  if (envApiUrl.trim().isNotEmpty) {
    dotenv.env['API_URL'] = envApiUrl.trim();
  } else if (cachedWinningUrl != null && cachedWinningUrl.isNotEmpty) {
    dotenv.env['API_URL'] = cachedWinningUrl;
  } else if (!isHttpsWeb && (dotenv.env['API_URL'] == null || dotenv.env['API_URL']!.trim().isEmpty)) {
    dotenv.env['API_URL'] = 'http://127.0.0.1:8000';
  }

  // A autodescoberta dinâmica do backend roda em background pós-runApp para não bloquear o boot.

  final supabaseUrl = dotenv.env['SUPABASE_URL'];
  final supabaseKey = dotenv.env['SUPABASE_ANON_KEY'];
  if (supabaseUrl == null || supabaseUrl.isEmpty || supabaseKey == null || supabaseKey.isEmpty) {
    throw Exception(
        'Variáveis de ambiente ausentes. Verifique o arquivo .env ou a configuração de compilação.');
  }

  await Supabase.initialize(
    url: supabaseUrl,
    publishableKey: supabaseKey,
    authOptions: const FlutterAuthClientOptions(
      authFlowType: AuthFlowType.pkce,
    ),
  );

  // Inicialização de serviços essenciais após o Supabase estar pronto
  LegalConsentService.instance.init(prefs);
  ThemeNotifier.instance.init(prefs);
  StoreService.instance.init(prefs);
  await SettingsService.instance.initialize();
  AudioManager.instance.initialize();

  // Edge-to-edge preserva barras do sistema e acessibilidade (TalkBack/gestos)
  if (!kIsWeb) {
    await SystemChrome.setEnabledSystemUIMode(SystemUiMode.edgeToEdge);
  }

  Supabase.instance.client.auth.onAuthStateChange.listen((data) {
    if (kDebugMode) {
      debugPrint('[Auth] Evento: ${data.event}');
    }
    final session = data.session;
    if (session != null) {
      unawaited(SessionManager.instance.saveSession(session));
    }
    if (data.event == AuthChangeEvent.signedOut) {
      unawaited(SessionManager.instance.clearSession());
      unawaited(ApiCacheManager.instance.clearAll());
      DashboardRepositoryImpl.invalidateCache();
      StoreService.instance.clearUserCache();
      AppProgressionNotifier.instance.reset();
      unawaited(DeveloperEnclaveSession.instance.lock());
      unawaited(ThemeNotifier.instance.reloadForUser());
    } else if (data.event == AuthChangeEvent.signedIn ||
        data.event == AuthChangeEvent.userUpdated) {
      unawaited(ApiCacheManager.instance.clearAll());
      DashboardRepositoryImpl.invalidateCache();
      StoreService.instance.clearUserCache();
      unawaited(ThemeNotifier.instance.reloadForUser());
    }
  });

  unawaited(AppLogger.instance.init());

  runApp(const ProviderScope(child: MyApp()));

  // Autodescoberta assíncrona do backend após runApp para inicialização instantânea da UI
  unawaited(AppConfig.discoverWorkingBackendUrl().catchError((_) => AppConfig.backendBaseUrl));
}

class AuthGate extends StatefulWidget {
  const AuthGate({super.key});

  @override
  State<AuthGate> createState() => _AuthGateState();
}

class _AuthGateState extends State<AuthGate> {
  bool _hasError = false;
  String _errorMessage = '';
  String _loadingMessage = 'Verificando sua conta...';

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) {
      _checkAuth();
    });
  }

  Future<void> _checkAuth() async {
    if (mounted) setState(() => _loadingMessage = 'Verificando integridade...');

    // Auditoria de integridade em runtime antes de acessar qualquer dado protegido
    final securityReport = await SecurityGuard.auditDeviceIntegrity();
    await SecurityGuard.enforcePolicy(securityReport);
    if (securityReport.threatLevel == SecurityThreatLevel.compromised) {
      await SessionManager.instance.clearSession();
      await ApiCacheManager.instance.clearAll();
      if (mounted) {
        Navigator.pushReplacementNamed(context, '/welcome');
      }
      return;
    }

    if (mounted) setState(() => _loadingMessage = 'Validando sessão...');

    // Validação resiliente: recupera de cache se necessário, faz refresh antecipado
    // e tolera falhas de rede no F5 sem chamar signOut() destrutivo.
    final isSessionValid = await SessionManager.instance.validateAndRefreshSession();

    if (!isSessionValid) {
      if (mounted) Navigator.pushReplacementNamed(context, '/welcome');
      return;
    }

    final session = Supabase.instance.client.auth.currentSession;
    if (session == null) {
      if (mounted) Navigator.pushReplacementNamed(context, '/welcome');
      return;
    }

    try {
      if (mounted) setState(() => _loadingMessage = 'Conectando ao servidor...');

      final isHttpsWeb = kIsWeb && Uri.base.scheme == 'https';
      final configuredUrl = AppConfig.backendBaseUrl;

      final prefs = await SharedPreferences.getInstance();
      final rawCached = prefs.getString('tupilingo_last_winning_api_url')?.trim();
      final cachedWinningUrl = (isHttpsWeb && rawCached != null && !rawCached.startsWith('https://'))
          ? null
          : rawCached;

      // Consulta dinâmica de fallback ao túnel Cloudflare sem bloquear o AuthGate
      String? dynamicTunnelUrl;
      try {
        dynamicTunnelUrl = await AppConfig.refreshTunnelUrl()
            .timeout(const Duration(milliseconds: 1200), onTimeout: () => null);
      } catch (_) {}

      // Lista de candidatos de rede testados em paralelo:
      // No HTTPS Web, descarta automaticamente qualquer URL insegura http:// (evita erro de Mixed Content)
      final candidateUrls = <String>{
        if (cachedWinningUrl != null && cachedWinningUrl.isNotEmpty) cachedWinningUrl,
        if (dynamicTunnelUrl != null && dynamicTunnelUrl.isNotEmpty) dynamicTunnelUrl,
        configuredUrl,
        AppConfig.flyProductionUrl,
        if (!isHttpsWeb && kDebugMode) ...[
          'http://127.0.0.1:8000',
          'http://10.0.2.2:8000',
        ],
      }.where((url) => !isHttpsWeb || url.startsWith('https://')).toList();

      http.Response? response;
      const int maxAttempts = 3;

      for (int attempt = 0; attempt < maxAttempts; attempt++) {
        if (mounted) {
          setState(() {
            _loadingMessage = attempt == 0
                ? 'Conectando ao servidor...'
                : 'Estabelecendo conexão (${attempt + 1}/$maxAttempts)...';
          });
        }

        final currentToken =
            Supabase.instance.client.auth.currentSession?.accessToken ?? session.accessToken;

        // Dispara todos os candidatos em paralelo. O primeiro que responder ganha!
        final winner = await _raceCandidateEndpoints(candidateUrls, currentToken);
        if (winner != null) {
          response = winner.response;
          dotenv.env['API_URL'] = winner.url; // Sincroniza o endpoint vencedor
          await prefs.setString('tupilingo_last_winning_api_url', winner.url);
          break;
        }

        // Aguarda backoff progressivo apenas se nenhum candidato respondeu (ex: Django ainda subindo)
        if (attempt < maxAttempts - 1) {
          await Future.delayed(Duration(milliseconds: 300 * (attempt + 1)));
        }
      }

      if (response == null) {
        throw Exception('Não foi possível conectar ao servidor em nenhum dos endpoints.');
      }

      if (!mounted) return;

      if (response.statusCode == 200) {
        final data = jsonDecode(response.body);
        if (data["exists"] == true) {
          // Marca consentimento legal para conta ativa/existente
          await LegalConsentService.instance.saveConsent(termsAccepted: true, disclaimerAccepted: true);

          // Sincronização assíncrona do catálogo da loja em segundo plano (não bloqueia a tela)
          unawaited(StoreService.instance.fetchCatalog().then((_) {}).catchError((e) {
            debugPrint('[AuthGate] Erro ao sincronizar catálogo: $e');
          }));

          if (!mounted) return;

          // FLUTTER-006: Usa o contrato V2 da API (variante_ativa + ja_testou).
          // O antigo campo tupi_level foi removido; o nível agora é por variante.
          final varianteAtiva = data["variante_ativa"];
          final bool jaTestou = varianteAtiva?["ja_testou"] == true;

          if (jaTestou) {
            // Usuário já completou o nivelamento para a variante ativa → vai para Home
            Navigator.pushReplacementNamed(context, '/home');
          } else if (varianteAtiva != null) {
            // Variante ativa existe mas ainda não foi nivelado → fluxo de nivelamento
            final String varianteNome = varianteAtiva["nome"]?.toString() ?? 'iniciante';
            Navigator.pushReplacement(
              context,
              MaterialPageRoute(
                builder: (_) => TesteScreen(
                  nivel: varianteNome,
                ),
              ),
            );
          } else {
            // Sem variante ativa → usuário precisa escolher língua / fazer nivelamento
            Navigator.pushReplacement(
              context,
              MaterialPageRoute(
                builder: (_) => const TesteScreen(nivel: 'iniciante'),
              ),
            );
          }
        } else {
          Navigator.pushReplacementNamed(context, '/intro');
        }
      } else {
        setState(() {
          _hasError = true;
          _errorMessage = "Erro no servidor. Tente novamente.";
        });
      }
    } catch (_) {
      if (mounted) {
        setState(() {
          _hasError = true;
          _errorMessage = "Erro de conexão com o servidor. Tente novamente.";
        });
      }
    }
  }

  /// Dispara requisições simultâneas para todos os endpoints candidatos em paralelo (Parallel Race).
  /// Fase 1: Healthcheck ultrarrápido (/api/health/) para descobrir instantaneamente (~10ms)
  /// se o servidor está acessível via ADB USB, Wi-Fi ou Gateway.
  /// Fase 2: Com o endpoint ativo confirmado, consulta check-user de forma direta e limpa.
  Future<({String url, http.Response response})?> _raceCandidateEndpoints(
    List<String> candidates,
    String token, {
    Duration candidateTimeout = const Duration(seconds: 4),
  }) async {
    if (candidates.isEmpty) return null;

    // FASE 1: Dispara health check ultra rápido em paralelo (~10ms via ADB USB ou Wi-Fi local).
    final healthCompleter = Completer<String?>();
    int healthPending = candidates.length;

    for (final candidate in candidates) {
      http
          .get(Uri.parse('$candidate/api/health/'))
          .timeout(const Duration(milliseconds: 3500))
          .then((res) {
            if (!healthCompleter.isCompleted && res.statusCode == 200) {
              healthCompleter.complete(candidate);
              return;
            }
            healthPending--;
            if (healthPending <= 0 && !healthCompleter.isCompleted) {
              healthCompleter.complete(null);
            }
          })
          .catchError((_) {
            healthPending--;
            if (healthPending <= 0 && !healthCompleter.isCompleted) {
              healthCompleter.complete(null);
            }
          });
    }

    final fastWinner = await healthCompleter.future;

    if (fastWinner != null) {
      try {
        final res = await http.post(
          Uri.parse('$fastWinner/api/v1/auth/check-user'),
          headers: {
            'Authorization': 'Bearer $token',
            'Content-Type': 'application/json',
          },
        ).timeout(const Duration(seconds: 6));

        if (res.statusCode == 200 || res.statusCode == 401 || res.statusCode == 403) {
          return (url: fastWinner, response: res);
        }
      } catch (_) {}
    }

    // FASE 2 (Fallback): Race concorrente direto no check-user caso o healthcheck falhe
    final completer = Completer<({String url, http.Response response})?>();
    int pending = candidates.length;

    for (final candidate in candidates) {
      http
          .post(
            Uri.parse('$candidate/api/v1/auth/check-user'),
            headers: {
              'Authorization': 'Bearer $token',
              'Content-Type': 'application/json',
            },
          )
          .timeout(candidateTimeout)
          .then((res) {
            if (!completer.isCompleted) {
              if (res.statusCode == 200 || res.statusCode == 401 || res.statusCode == 403) {
                completer.complete((url: candidate, response: res));
                return;
              }
            }
            pending--;
            if (pending <= 0 && !completer.isCompleted) {
              completer.complete(null);
            }
          })
          .catchError((_) {
            pending--;
            if (pending <= 0 && !completer.isCompleted) {
              completer.complete(null);
            }
          });
    }

    return completer.future;
  }

  @override
  Widget build(BuildContext context) {
    if (_hasError) {
      return Scaffold(
        backgroundColor: AppTheme.bg(context),
        body: Center(
          child: Padding(
            padding: const EdgeInsets.symmetric(horizontal: 32),
            child: Column(
              mainAxisAlignment: MainAxisAlignment.center,
              children: [
                const Icon(Icons.wifi_off_rounded, color: Color(0xFFD08A45), size: 56),
                const SizedBox(height: 20),
                Text(
                  _errorMessage,
                  style: TextStyle(
                    color: AppTheme.textSecondary(context),
                    fontSize: 16,
                  ),
                  textAlign: TextAlign.center,
                ),
                const SizedBox(height: 8),
                Text(
                  'Endereço configurado: ${dotenv.env['API_URL'] ?? 'http://127.0.0.1:8000'}',
                  style: TextStyle(
                    color: AppTheme.textSecondary(context).withValues(alpha: 0.6),
                    fontSize: 12,
                  ),
                  textAlign: TextAlign.center,
                ),
                const SizedBox(height: 24),
                SizedBox(
                  width: double.infinity,
                  height: 48,
                  child: ElevatedButton(
                    onPressed: () {
                      setState(() {
                        _hasError = false;
                        _loadingMessage = 'Verificando sua conta...';
                      });
                      _checkAuth();
                    },
                    style: ElevatedButton.styleFrom(
                      backgroundColor: const Color(0xFFD08A45),
                      foregroundColor: Colors.white,
                      shape: RoundedRectangleBorder(
                        borderRadius: BorderRadius.circular(16),
                      ),
                    ),
                    child: const Text(
                      'Tentar Novamente',
                      style: TextStyle(fontWeight: FontWeight.bold, fontSize: 15),
                    ),
                  ),
                ),
                const SizedBox(height: 12),
                SizedBox(
                  width: double.infinity,
                  height: 48,
                  child: OutlinedButton.icon(
                    onPressed: () => _showServerConfigDialog(context),
                    icon: const Icon(Icons.settings_ethernet_rounded, size: 20),
                    label: const Text(
                      'Configurar Servidor (API)',
                      style: TextStyle(fontWeight: FontWeight.w600, fontSize: 14),
                    ),
                    style: OutlinedButton.styleFrom(
                      foregroundColor: AppTheme.textPrimary(context),
                      side: BorderSide(color: AppTheme.border(context)),
                      shape: RoundedRectangleBorder(
                        borderRadius: BorderRadius.circular(16),
                      ),
                    ),
                  ),
                ),
                const SizedBox(height: 12),
                TextButton(
                  onPressed: () async {
                    await Supabase.instance.client.auth.signOut();
                    if (context.mounted) {
                      Navigator.pushReplacementNamed(context, '/welcome');
                    }
                  },
                  child: Text(
                    'Sair da conta',
                    style: TextStyle(color: AppTheme.textSecondary(context)),
                  ),
                ),
              ],
            ),
          ),
        ),
      );
    }

    // FLUTTER-005: loading com mensagem progressiva
    return Scaffold(
      backgroundColor: AppTheme.bg(context),
      body: Center(
        child: Column(
          mainAxisAlignment: MainAxisAlignment.center,
          children: [
            const CircularProgressIndicator(color: Color(0xFFD08A45)),
            const SizedBox(height: 20),
            Text(
              _loadingMessage,
              style: TextStyle(
                color: AppTheme.textSecondary(context),
                fontSize: 14,
                fontWeight: FontWeight.w500,
              ),
            ),
          ],
        ),
      ),
    );
  }

  Future<void> _showServerConfigDialog(BuildContext context) async {
    if (kReleaseMode) return;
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
                        'Configurar Servidor',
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
                    'Informe a URL do túnel Cloudflare (https://...trycloudflare.com) ou IP local do servidor.',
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
                      if (mounted) {
                        setState(() {
                          _hasError = false;
                          _loadingMessage = 'Conectando ao servidor configurado...';
                        });
                        _checkAuth();
                      }
                    },
                    style: ElevatedButton.styleFrom(
                      backgroundColor: const Color(0xFFD08A45),
                      foregroundColor: Colors.white,
                      shape: RoundedRectangleBorder(
                        borderRadius: BorderRadius.circular(12),
                      ),
                      padding: const EdgeInsets.symmetric(vertical: 14),
                    ),
                    child: const Text('Salvar e Conectar', style: TextStyle(fontWeight: FontWeight.bold)),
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

class MyApp extends StatelessWidget {
  const MyApp({super.key});

  ThemeData _applyA11yTheme(ThemeData base, SettingsService settings) {
    if (!settings.dyslexiaFriendly) return base;
    return base.copyWith(
      textTheme: AppTheme.applyDyslexiaTypography(base.textTheme),
    );
  }

  @override
  Widget build(BuildContext context) {
    return ListenableBuilder(
      listenable: Listenable.merge([
        ThemeNotifier.instance,
        SettingsService.instance,
      ]),
      builder: (context, _) {
        final currentMode = ThemeNotifier.instance.value;
        final settings = SettingsService.instance;
        final lightTheme = _applyA11yTheme(
          settings.highContrast
              ? AppTheme.highContrastLightTheme
              : AppTheme.lightTheme,
          settings,
        );
        final darkTheme = _applyA11yTheme(
          settings.highContrast
              ? AppTheme.highContrastDarkTheme
              : AppTheme.darkTheme,
          settings,
        );

        return MaterialApp(
          debugShowCheckedModeBanner: false,
          title: 'TupiLingo',
          locale: const Locale('pt', 'BR'),
          supportedLocales: const [
            Locale('pt', 'BR'),
            Locale('en', 'US'),
          ],
          localizationsDelegates: GlobalMaterialLocalizations.delegates,
          theme: lightTheme,
          darkTheme: darkTheme,
          highContrastTheme: _applyA11yTheme(
            AppTheme.highContrastLightTheme,
            settings,
          ),
          highContrastDarkTheme: _applyA11yTheme(
            AppTheme.highContrastDarkTheme,
            settings,
          ),
          themeMode: currentMode,
          initialRoute: '/',
          builder: (context, child) {
            final mq = MediaQuery.of(context);
            final systemScale = mq.textScaler.scale(1.0);
            final effectiveScale =
                (systemScale * settings.fontScale).clamp(0.85, 2.0);
            return MediaQuery(
              data: mq.copyWith(
                textScaler: TextScaler.linear(effectiveScale),
              ),
              child: ColorBlindFilter(
                mode: settings.colorBlindMode,
                child: child ?? const SizedBox.shrink(),
              ),
            );
          },
          routes: {
            '/': (_) => const AuthGate(),
            '/login': (_) => const LoginScreen(),
            '/home': (_) => const HomeScreen(),
            '/register': (_) => const RegisterScreen(),
            '/welcome': (_) => const WelcomeScreen(),
            '/intro': (_) => const IntroFlowScreen(),
            '/admin/platform': (_) => const PlatformSuiteShell(initialIndex: 0),
            '/admin/developer': (_) => const PlatformSuiteShell(initialIndex: 0),
            '/admin/security': (_) => const PlatformSuiteShell(initialIndex: 1),
          },
          onGenerateRoute: (settings) {
            if (settings.name != null && settings.name!.startsWith('/?')) {
              return MaterialPageRoute(
                builder: (context) => const AuthGate(),
                settings: settings,
              );
            }
            return null;
          },
        );
      },
    );
  }
}

class WelcomeScreen extends StatelessWidget {
  const WelcomeScreen({super.key});

  static const Color backgroundColor = Color(0xFFF3F2E8);
  static const Color titleColor = Color(0xFF0E5D4E);
  static const Color subtitleColor = Color(0xFF565D6D);
  static const Color primaryButtonColor = Color(0xFF9A5B1A);
  static const Color secondaryTextColor = Color(0xFF0E5D4E);

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: backgroundColor,
      body: SafeArea(
        child: SingleChildScrollView(
          padding: const EdgeInsets.symmetric(horizontal: 24, vertical: 24),
          child: Column(
            children: [
              const SizedBox(height: 36),

              Semantics(
                label: 'Mascote do TupiLingo',
                image: true,
                child: const TupiMascot(),
              ),

              const SizedBox(height: 20),

              Semantics(
                header: true,
                child: const Text(
                  'TupiLingo',
                  textAlign: TextAlign.center,
                  style: TextStyle(
                    fontSize: 42,
                    fontWeight: FontWeight.bold,
                    color: titleColor,
                    height: 1,
                  ),
                ),
              ),

            const SizedBox(height: 16),

            const SizedBox(
              width: 280,
              child: Text(
                "Eikuaa nde rapo, emo'ĩ nde rekove porãve.\n(Conheça suas raízes, fortaleça sua vida.)",
                textAlign: TextAlign.center,
                style: TextStyle(
                  fontSize: 14,
                  fontWeight: FontWeight.w600,
                  color: subtitleColor,
                  height: 1.4,
                ),
              ),
            ),

            const SizedBox(height: 24),

            const SizedBox(height: 32),

            Padding(
              padding: const EdgeInsets.symmetric(horizontal: 24),
              child: SizedBox(
                width: double.infinity,
                height: 70,
                child: ElevatedButton(
                  onPressed: () {
                    Navigator.pushReplacementNamed(context, '/intro');
                  },
                  style: ElevatedButton.styleFrom(
                    elevation: 4,
                    backgroundColor: primaryButtonColor,
                    foregroundColor: Colors.white,
                    shape: RoundedRectangleBorder(
                      borderRadius: BorderRadius.circular(25),
                    ),
                    shadowColor: Colors.black.withValues(alpha: 0.2),
                  ),
                  child: const Text(
                    'COMEÇAR AGORA',
                    style: TextStyle(
                      fontSize: 18,
                      fontWeight: FontWeight.bold,
                      letterSpacing: 0.3,
                    ),
                  ),
                ),
              ),
            ),

            const SizedBox(height: 20),

            Padding(
              padding: const EdgeInsets.symmetric(horizontal: 24),
              child: SizedBox(
                width: double.infinity,
                height: 70,
                child: OutlinedButton(
                  onPressed: () {
                    Navigator.push(
                      context,
                      MaterialPageRoute(
                        builder: (context) => const LoginScreen(),
                      ),
                    );
                  },
                  style: OutlinedButton.styleFrom(
                    backgroundColor: Colors.white,
                    side: const BorderSide(color: Color(0xFFD0D0D0), width: 2),
                    shape: RoundedRectangleBorder(
                      borderRadius: BorderRadius.circular(25),
                    ),
                  ),
                  child: const Text(
                    'JÁ TENHO UMA CONTA',
                    style: TextStyle(
                      color: secondaryTextColor,
                      fontSize: 18,
                      fontWeight: FontWeight.bold,
                      letterSpacing: 0.3,
                    ),
                  ),
                ),
              ),
            ),

            const SizedBox(height: 40),
          ],
        ),
        ),
      ),
    );
  }
}

class TupiMascot extends StatelessWidget {
  const TupiMascot({super.key});

  @override
  Widget build(BuildContext context) {
    return Semantics(
      label: 'Mascote TupiLingo',
      child: SizedBox(
        width: 190,
        height: 185,
        child: Stack(
          alignment: Alignment.center,
          children: [
            Positioned(
              top: 20,
              left: 20,
              child: Container(
                width: 150,
                height: 150,
                decoration: BoxDecoration(
                  color: const Color(0xFFD97900),
                  borderRadius: BorderRadius.circular(48),
                  boxShadow: [
                    BoxShadow(
                      color: Colors.black.withValues(alpha: 0.12),
                      blurRadius: 18,
                      offset: const Offset(0, 8),
                    ),
                  ],
                ),
              ),
            ),

            Positioned(
              top: 0,
              left: 28,
              child: Container(
                width: 40,
                height: 40,
                decoration: const BoxDecoration(
                  color: Color(0xFF7A4A22),
                  shape: BoxShape.circle,
                ),
              ),
            ),

            Positioned(
              top: 0,
              right: 28,
              child: Container(
                width: 40,
                height: 40,
                decoration: const BoxDecoration(
                  color: Color(0xFF7A4A22),
                  shape: BoxShape.circle,
                ),
              ),
            ),

            Positioned(top: 58, left: 52, child: _buildEye()),
            Positioned(top: 58, right: 52, child: _buildEye()),

            Positioned(
              top: 92,
              left: 44,
              child: Container(
                width: 18,
                height: 10,
                decoration: BoxDecoration(
                  color: const Color(0xFFFFA4A4),
                  borderRadius: BorderRadius.circular(5),
                ),
              ),
            ),

            Positioned(
              top: 92,
              right: 44,
              child: Container(
                width: 18,
                height: 10,
                decoration: BoxDecoration(
                  color: const Color(0xFFFFA4A4),
                  borderRadius: BorderRadius.circular(5),
                ),
              ),
            ),

            Positioned(
              top: 95,
              child: Container(
                width: 68,
                height: 44,
                decoration: BoxDecoration(
                  color: const Color(0xFF6B3B1F),
                  borderRadius: BorderRadius.circular(18),
                ),
              ),
            ),

            Positioned(
              top: 104,
              child: Container(
                width: 18,
                height: 10,
                decoration: BoxDecoration(
                  color: Colors.black,
                  borderRadius: BorderRadius.circular(4),
                ),
              ),
            ),

            Positioned(
              top: 118,
              child: Container(
                width: 12,
                height: 16,
                decoration: BoxDecoration(
                  color: Colors.white,
                  borderRadius: BorderRadius.circular(3),
                ),
              ),
            ),
          ],
        ),
      ),
    );
  }

  Widget _buildEye() {
    return SizedBox(
      width: 28,
      height: 28,
      child: Stack(
        children: [
          const CircleAvatar(radius: 14, backgroundColor: Colors.black),
          Positioned(
            top: 5,
            left: 6,
            child: Container(
              width: 7,
              height: 7,
              decoration: const BoxDecoration(
                color: Colors.white,
                shape: BoxShape.circle,
              ),
            ),
          ),
        ],
      ),
    );
  }
}
