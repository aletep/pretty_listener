import 'package:flutter/material.dart';
import 'package:flutter_localizations/flutter_localizations.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';

import 'auth/auth_controller.dart';
import 'core/app_theme.dart';
import 'l10n/generated/app_localizations.dart';
import 'screens/dialog_detail_screen.dart';
import 'screens/dialogs_screen.dart';
import 'screens/import_screen.dart';
import 'screens/login_screen.dart';
import 'screens/record_screen.dart';
import 'screens/settings_screen.dart';
import 'screens/speakers_screen.dart';
import 'state/app_state.dart';
import 'widgets/adaptive_shell.dart';
import 'widgets/common.dart';

final routerProvider = Provider<GoRouter>((ref) {
  final auth = ref.read(authControllerProvider);
  return GoRouter(
    refreshListenable: auth,
    redirect: (context, state) {
      final location = state.matchedLocation;
      final checking = auth.status == AuthStatus.checking;
      final signedIn = auth.isAuthenticated;
      final authRoute = location == '/login' || location == '/splash';
      String? safeReturn(String? value) {
        if (value == null || !value.startsWith('/') || value.startsWith('//')) {
          return null;
        }
        final target = Uri.tryParse(value);
        if (target == null ||
            target.path == '/login' ||
            target.path == '/splash') {
          return null;
        }
        return target.toString();
      }

      if (checking) {
        if (location == '/splash' || location == '/login') return null;
        return Uri(
          path: '/splash',
          queryParameters: {'from': state.uri.toString()},
        ).toString();
      }
      if (!signedIn) {
        if (location == '/login') return null;
        final intended = location == '/splash'
            ? safeReturn(state.uri.queryParameters['from'])
            : state.uri.toString();
        return Uri(
          path: '/login',
          queryParameters: intended == null ? null : {'from': intended},
        ).toString();
      }
      if (authRoute) {
        return safeReturn(auth.takePostLoginRoute()) ??
            safeReturn(state.uri.queryParameters['from']) ??
            '/dialogs';
      }
      if (location == '/') return '/dialogs';
      return null;
    },
    routes: [
      GoRoute(
        path: '/splash',
        builder: (context, state) => const AppSplashScreen(),
      ),
      GoRoute(path: '/login', builder: (context, state) => const LoginScreen()),
      ShellRoute(
        builder: (context, state, child) =>
            AdaptiveAppShell(location: state.uri.path, child: child),
        routes: [
          GoRoute(
            path: '/dialogs',
            builder: (context, state) => const DialogsScreen(),
          ),
          GoRoute(
            path: '/dialogs/:dialogId',
            redirect: (context, state) =>
                '/dialogs/${state.pathParameters['dialogId']}/transcript',
          ),
          GoRoute(
            path: '/dialogs/:dialogId/:tab',
            builder: (context, state) => DialogDetailScreen(
              dialogId: state.pathParameters['dialogId']!,
              tab: state.pathParameters['tab'] ?? 'transcript',
            ),
          ),
          GoRoute(
            path: '/record',
            builder: (context, state) => RecordScreen(
              initialDialogId: state.uri.queryParameters['dialog'],
            ),
          ),
          GoRoute(
            path: '/import',
            builder: (context, state) => const ImportScreen(),
          ),
          GoRoute(
            path: '/speakers',
            builder: (context, state) => const SpeakersScreen(),
          ),
          GoRoute(
            path: '/settings',
            builder: (context, state) => const SettingsScreen(),
          ),
        ],
      ),
    ],
    errorBuilder: (context, state) => AppErrorScreen(
      error: state.error ?? StateError('Route not found'),
      onRetry: () => context.go('/dialogs'),
    ),
  );
});

class PrettyListenerApp extends ConsumerWidget {
  const PrettyListenerApp({super.key});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final themeMode = ref.watch(themeModeProvider).mode;
    final locale = ref.watch(localeProvider).locale;
    final router = ref.watch(routerProvider);
    return MaterialApp.router(
      title: 'Pretty Listener',
      debugShowCheckedModeBanner: false,
      theme: AppTheme.light(),
      darkTheme: AppTheme.dark(),
      themeMode: themeMode,
      locale: locale,
      supportedLocales: AppLocalizations.supportedLocales,
      localizationsDelegates: const [
        AppLocalizations.delegate,
        GlobalMaterialLocalizations.delegate,
        GlobalCupertinoLocalizations.delegate,
        GlobalWidgetsLocalizations.delegate,
      ],
      localeResolutionCallback: (deviceLocale, supported) {
        if (locale != null) return locale;
        final language = deviceLocale?.languageCode;
        return supported.cast<Locale>().firstWhere(
          (item) => item.languageCode == language,
          orElse: () => const Locale('en'),
        );
      },
      routerConfig: router,
    );
  }
}
