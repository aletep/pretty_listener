import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'app.dart';
import 'core/app_config.dart';
import 'core/url_strategy.dart';
import 'state/app_state.dart';

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  configureUrlStrategy();
  final preferences = await SharedPreferences.getInstance();
  final config = AppConfig.fromEnvironment();
  config.validateForProduction();
  final container = ProviderContainer(
    overrides: [
      appConfigProvider.overrideWithValue(config),
      sharedPreferencesProvider.overrideWithValue(preferences),
    ],
  );
  unawaited(container.read(authControllerProvider).initialize());
  runApp(
    UncontrolledProviderScope(
      container: container,
      child: const PrettyListenerApp(),
    ),
  );
}
