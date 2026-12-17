import 'package:flutter/material.dart';
import 'package:supabase_flutter/supabase_flutter.dart';
import 'package:tupi_lingo/core/network/api_client.dart';
import 'package:tupi_lingo/core/security/developer_enclave_session.dart';
import 'package:tupi_lingo/core/theme/app_theme.dart';
import 'developer_console/developer_console_screen.dart';
import 'security_console/security_console_screen.dart';
import 'shared/glass_sidebar.dart';

/// Painel Administrativo integrado do TupiLingo.
/// Permite o gerenciamento de métricas, operações e segurança.
class PlatformSuiteShell extends StatefulWidget {
  final int initialIndex;

  const PlatformSuiteShell({
    super.key,
    this.initialIndex = 0,
  });

  @override
  State<PlatformSuiteShell> createState() => _PlatformSuiteShellState();
}

class _PlatformSuiteShellState extends State<PlatformSuiteShell> {
  late int _currentIndex;
  bool _isCheckingAuth = true;
  bool _isAuthorized = false;

  @override
  void initState() {
    super.initState();
    _currentIndex = widget.initialIndex;
    _verifyAdminAccess();
  }

  Future<void> _verifyAdminAccess() async {
    final session = Supabase.instance.client.auth.currentSession;
    if (session == null) {
      _redirectHome();
      return;
    }

    if (DeveloperEnclaveSession.instance.isUnlocked) {
      if (mounted) {
        setState(() {
          _isAuthorized = true;
          _isCheckingAuth = false;
        });
      }
      return;
    }

    try {
      final response = await ApiClient.get('/api/v1/auth/admin-check');
      if (response.statusCode == 200) {
        if (mounted) {
          setState(() {
            _isAuthorized = true;
            _isCheckingAuth = false;
          });
        }
        return;
      }
    } catch (_) {}

    _redirectHome();
  }

  void _redirectHome() {
    if (!mounted) return;
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted) return;
      Navigator.of(context).pushReplacementNamed('/home');
    });
  }

  @override
  Widget build(BuildContext context) {
    if (_isCheckingAuth || !_isAuthorized) {
      return Scaffold(
        backgroundColor: AppTheme.bg(context),
        body: const Center(child: CircularProgressIndicator()),
      );
    }
    return LayoutBuilder(
      builder: (context, constraints) {
        final isDesktop = constraints.maxWidth >= 768;

        final titles = [
          'Developer Console',
          'Segurança & Observabilidade',
        ];

        final activeConsole = IndexedStack(
          index: _currentIndex,
          children: const [
            DeveloperConsoleScreen(),
            SecurityConsoleScreen(),
          ],
        );

        if (isDesktop) {
          return Scaffold(
            backgroundColor: AppTheme.bg(context),
            body: Row(
              children: [
                // Barra de Navegação Lateral Desktop
                GlassSidebar(
                  selectedIndex: _currentIndex,
                  onDestinationSelected: (index) {
                    setState(() => _currentIndex = index);
                  },
                  onBackToApp: () {
                    final nav = Navigator.of(context);
                    if (nav.canPop()) {
                      nav.pop();
                    } else {
                      nav.pushReplacementNamed('/home');
                    }
                  },
                ),

                // Console Ativo
                Expanded(child: activeConsole),
              ],
            ),
          );
        }

        // Layout Mobile (< 768px):
        return Scaffold(
          backgroundColor: AppTheme.bg(context),
          appBar: AppBar(
            backgroundColor: AppTheme.surface(context),
            elevation: 0,
            leading: Builder(
              builder: (ctx) => IconButton(
                icon: Icon(Icons.menu_rounded, color: AppTheme.accent(context)),
                onPressed: () => Scaffold.of(ctx).openDrawer(),
                tooltip: 'Menu de Consoles',
              ),
            ),
            title: Text(
              titles[_currentIndex],
              style: TextStyle(
                color: AppTheme.textPrimary(context),
                fontSize: 16,
                fontWeight: FontWeight.w700,
                letterSpacing: 0.2,
              ),
            ),
            actions: [
              IconButton(
                icon: Icon(Icons.arrow_back_rounded, color: AppTheme.textSecondary(context)),
                onPressed: () {
                  final nav = Navigator.of(context);
                  if (nav.canPop()) {
                    nav.pop();
                  } else {
                    nav.pushReplacementNamed('/home');
                  }
                },
                tooltip: 'Voltar ao App',
              ),
            ],
            bottom: PreferredSize(
              preferredSize: const Size.fromHeight(1.0),
              child: Container(
                color: AppTheme.border(context),
                height: 1.0,
              ),
            ),
          ),
          drawer: Drawer(
            backgroundColor: AppTheme.surface(context),
            child: SafeArea(
              child: GlassSidebar(
                width: double.infinity,
                selectedIndex: _currentIndex,
                onDestinationSelected: (index) {
                  setState(() => _currentIndex = index);
                  Navigator.of(context).pop();
                },
                onBackToApp: () {
                  Navigator.of(context).pop();
                  final nav = Navigator.of(context);
                  if (nav.canPop()) {
                    nav.pop();
                  } else {
                    nav.pushReplacementNamed('/home');
                  }
                },
              ),
            ),
          ),
          body: activeConsole,
        );
      },
    );
  }
}
