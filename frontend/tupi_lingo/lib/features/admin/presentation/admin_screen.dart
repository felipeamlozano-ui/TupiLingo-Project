import 'dart:convert';
import 'package:flutter/material.dart';

import 'capitulos_admin.dart';
import 'licoes_admin.dart';
import 'exercicios_admin.dart';
import 'platform_suite/platform_suite_shell.dart';
import '../../../../core/config/app_config.dart';
import '../../../../core/network/api_client.dart';
import '../../../../core/security/developer_enclave_session.dart';
import '../../../../core/theme/app_theme.dart';
import 'platform_suite/developer_console/widgets/security_gate_dialog.dart';

class AdminScreen extends StatefulWidget {
  const AdminScreen({super.key});

  @override
  State<AdminScreen> createState() => _AdminScreenState();
}

class _AdminScreenState extends State<AdminScreen> with SingleTickerProviderStateMixin {
  late TabController _tabController;
  bool _isLoading = true;
  String? _errorMessage;
  List<dynamic> _variantes = [];

  @override
  void initState() {
    super.initState();
    _tabController = TabController(length: 3, vsync: this);
    if (DeveloperEnclaveSession.instance.isUnlocked) {
      _loadAdminData();
    } else {
      _isLoading = false;
    }
  }

  @override
  void dispose() {
    _tabController.dispose();
    super.dispose();
  }

  Future<void> _loadAdminData() async {
    setState(() {
      _isLoading = true;
      _errorMessage = null;
    });

    try {
      final res = await ApiClient.get('${AppConfig.backendBaseUrl}/api/v1/admin/trilha/dados/');

      if (res.statusCode == 200) {
        final dynamic data = jsonDecode(utf8.decode(res.bodyBytes));
        if (data is Map<String, dynamic> && data['success'] == true) {
          if (mounted) {
            setState(() {
              _variantes = data['variantes'] as List<dynamic>? ?? [];
              _isLoading = false;
            });
          }
          return;
        }
      }

      if (mounted) {
        setState(() {
          _isLoading = false;
          _errorMessage = res.statusCode == 403
              ? 'Acesso restrito: usuário sem privilégios de staff/admin.'
              : 'Falha ao carregar dados administrativos (Status ${res.statusCode})';
        });
      }
    } catch (_) {
      if (mounted) {
        setState(() {
          _isLoading = false;
          _errorMessage = 'Erro ao conectar com o servidor. Tente novamente.';
        });
      }
    }
  }

  @override
  Widget build(BuildContext context) {
    final isDark = AppTheme.isDark(context);
    final accentColor = isDark ? const Color(0xFF1EC9A5) : const Color(0xFF0E5D4E);

    return Scaffold(
      backgroundColor: AppTheme.bg(context),
      appBar: AppBar(
        backgroundColor: AppTheme.surface(context),
        elevation: 0,
        title: Row(
          children: [
            Icon(Icons.admin_panel_settings_rounded, color: accentColor, size: 22),
            const SizedBox(width: 8),
            Expanded(
              child: Text(
                'Gerenciador de Conteúdo',
                overflow: TextOverflow.ellipsis,
                style: TextStyle(
                  color: AppTheme.textPrimary(context),
                  fontSize: 16,
                  fontWeight: FontWeight.bold,
                ),
              ),
            ),
          ],
        ),
        actions: [
          IconButton(
            icon: const Icon(Icons.hub_rounded, color: Color(0xFF10B981)),
            tooltip: 'Abrir Painel Técnico (Platform Suite)',
            onPressed: () {
              Navigator.of(context).push(
                MaterialPageRoute(builder: (_) => const PlatformSuiteShell(initialIndex: 0)),
              );
            },
          ),
          IconButton(
            icon: Icon(Icons.refresh_rounded, color: accentColor),
            tooltip: 'Atualizar Dados',
            onPressed: _loadAdminData,
          ),
        ],
        bottom: TabBar(
          controller: _tabController,
          isScrollable: true,
          tabAlignment: TabAlignment.start,
          labelColor: accentColor,
          unselectedLabelColor: AppTheme.textSecondary(context),
          indicatorColor: accentColor,
          indicatorWeight: 3,
          labelStyle: const TextStyle(fontWeight: FontWeight.bold, fontSize: 13),
          tabs: const [
            Tab(text: 'Capítulos', icon: Icon(Icons.menu_book_rounded, size: 20)),
            Tab(text: 'Lições', icon: Icon(Icons.bookmark_added_rounded, size: 20)),
            Tab(text: 'Exercícios', icon: Icon(Icons.quiz_rounded, size: 20)),
          ],
        ),
      ),
      body: !DeveloperEnclaveSession.instance.isUnlocked
          ? Center(
              child: Padding(
                padding: const EdgeInsets.all(24),
                child: Column(
                  mainAxisAlignment: MainAxisAlignment.center,
                  children: [
                    Icon(Icons.security_rounded, color: accentColor, size: 56),
                    const SizedBox(height: 16),
                    Text(
                      'Enclave Bloqueado',
                      style: TextStyle(
                        color: AppTheme.textPrimary(context),
                        fontSize: 18,
                        fontWeight: FontWeight.bold,
                      ),
                    ),
                    const SizedBox(height: 8),
                    Text(
                      'Desbloqueie a sessão do Enclave para acessar o gerenciador administrativo.',
                      textAlign: TextAlign.center,
                      style: TextStyle(color: AppTheme.textSecondary(context)),
                    ),
                    const SizedBox(height: 20),
                    ElevatedButton.icon(
                      onPressed: () {
                        SecurityGateDialog.show(
                          context,
                          onAuthorized: () {
                            if (mounted) {
                              setState(() {});
                              _loadAdminData();
                            }
                          },
                        );
                      },
                      icon: const Icon(Icons.lock_open_rounded),
                      label: const Text('Desbloquear Enclave'),
                      style: ElevatedButton.styleFrom(
                        backgroundColor: accentColor,
                        foregroundColor: Colors.white,
                      ),
                    ),
                  ],
                ),
              ),
            )
          : _isLoading
          ? const Center(child: CircularProgressIndicator(color: Color(0xFF0E5D4E)))
          : _errorMessage != null
              ? Center(
                  child: Column(
                    mainAxisAlignment: MainAxisAlignment.center,
                    children: [
                      const Icon(Icons.lock_outline_rounded, color: Color(0xFFD32F2F), size: 48),
                      const SizedBox(height: 12),
                      Text(_errorMessage!, style: const TextStyle(color: Color(0xFF565D6D))),
                      const SizedBox(height: 16),
                      ElevatedButton(
                        onPressed: _loadAdminData,
                        style: ElevatedButton.styleFrom(backgroundColor: const Color(0xFF0E5D4E)),
                        child: const Text('Tentar Novamente', style: TextStyle(color: Colors.white)),
                      ),
                    ],
                  ),
                )
              : TabBarView(
                  controller: _tabController,
                  children: [
                    CapitulosAdminTab(variantes: _variantes, onRefresh: _loadAdminData),
                    LicoesAdminTab(variantes: _variantes, onRefresh: _loadAdminData),
                    ExerciciosAdminTab(variantes: _variantes, onRefresh: _loadAdminData),
                  ],
                ),
    );
  }
}
