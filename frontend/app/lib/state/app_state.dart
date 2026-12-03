import 'dart:ui';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../auth/auth_controller.dart';
import '../core/app_config.dart';
import '../data/pretty_listener_repository.dart';
import '../models/models.dart';

final appConfigProvider = Provider<AppConfig>(
  (ref) => throw StateError('AppConfig was not initialized.'),
);

final sharedPreferencesProvider = Provider<SharedPreferences>(
  (ref) => throw StateError('SharedPreferences was not initialized.'),
);

final authControllerProvider = ChangeNotifierProvider<AuthController>((ref) {
  return AuthController(
    ref.watch(appConfigProvider),
    ref.watch(sharedPreferencesProvider),
  );
});

final authIdentityProvider = Provider<String?>((ref) {
  return ref.watch(authControllerProvider).user?.id;
});

final repositoryProvider = Provider<PrettyListenerRepository>((ref) {
  final config = ref.watch(appConfigProvider);
  final preferences = ref.watch(sharedPreferencesProvider);
  ref.watch(authIdentityProvider);
  if (config.demoMode) return DemoPrettyListenerRepository(preferences);
  final auth = ref.read(authControllerProvider);
  // Recreate repositories and their dependent read providers on account changes.
  final repository = RestPrettyListenerRepository(
    config,
    preferences,
    auth.accessToken,
  );
  ref.onDispose(repository.dispose);
  return repository;
});

class ThemeModeController extends ChangeNotifier {
  ThemeModeController(this._preferences) {
    _mode = switch (_preferences.getString(_key)) {
      'light' => ThemeMode.light,
      'dark' => ThemeMode.dark,
      _ => ThemeMode.system,
    };
  }

  static const _key = 'pl_theme_mode';
  final SharedPreferences _preferences;
  late ThemeMode _mode;
  ThemeMode get mode => _mode;

  Future<void> setMode(ThemeMode mode) async {
    if (_mode == mode) return;
    _mode = mode;
    await _preferences.setString(_key, mode.name);
    notifyListeners();
  }
}

final themeModeProvider = ChangeNotifierProvider<ThemeModeController>((ref) {
  return ThemeModeController(ref.watch(sharedPreferencesProvider));
});

class LocaleController extends ChangeNotifier {
  LocaleController(this._preferences) {
    final saved = _preferences.getString(_key);
    _locale = saved == null ? null : Locale(saved);
  }

  static const _key = 'pl_locale';
  static const supportedCodes = {'en', 'ru', 'de', 'fr', 'it', 'es', 'pt'};
  final SharedPreferences _preferences;
  Locale? _locale;

  Locale? get locale => _locale;
  String get effectiveCode {
    if (_locale != null) return _locale!.languageCode;
    final system = PlatformDispatcher.instance.locale.languageCode;
    return supportedCodes.contains(system) ? system : 'en';
  }

  Future<void> setLocale(Locale? locale) async {
    _locale = locale;
    if (locale == null) {
      await _preferences.remove(_key);
    } else {
      await _preferences.setString(_key, locale.languageCode);
    }
    notifyListeners();
  }
}

final localeProvider = ChangeNotifierProvider<LocaleController>((ref) {
  return LocaleController(ref.watch(sharedPreferencesProvider));
});

final dialogsProvider = FutureProvider<List<ConversationDialog>>((ref) {
  ref.watch(authIdentityProvider);
  return ref.watch(repositoryProvider).listDialogs();
});

final dialogProvider = FutureProvider.family<ConversationDialog, String>((
  ref,
  id,
) {
  ref.watch(authIdentityProvider);
  return ref.watch(repositoryProvider).getDialog(id);
});

final utterancesProvider = FutureProvider.family<List<Utterance>, String>((
  ref,
  id,
) {
  ref.watch(authIdentityProvider);
  return ref.watch(repositoryProvider).listUtterances(id);
});

final speakersProvider = FutureProvider<List<Speaker>>((ref) {
  ref.watch(authIdentityProvider);
  return ref.watch(repositoryProvider).listSpeakers();
});

final summariesProvider = FutureProvider.family<List<DialogSummary>, String>((
  ref,
  id,
) {
  ref.watch(authIdentityProvider);
  return ref.watch(repositoryProvider).listSummaries(id);
});

final voiceprintConsentProvider = FutureProvider<bool>((ref) {
  ref.watch(authIdentityProvider);
  return ref.watch(repositoryProvider).getVoiceprintConsent();
});

void refreshDialogData(WidgetRef ref, String dialogId) {
  ref.invalidate(dialogsProvider);
  ref.invalidate(dialogProvider(dialogId));
  ref.invalidate(utterancesProvider(dialogId));
  ref.invalidate(summariesProvider(dialogId));
}
