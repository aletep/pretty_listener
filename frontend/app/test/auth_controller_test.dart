import 'dart:async';

import 'package:flutter_test/flutter_test.dart';
import 'package:pretty_listener/auth/auth_controller.dart';
import 'package:pretty_listener/auth/credential_store.dart';
import 'package:pretty_listener/core/app_config.dart';
import 'package:shared_preferences/shared_preferences.dart';

void main() {
  late SharedPreferences preferences;

  setUp(() async {
    SharedPreferences.setMockInitialValues({});
    preferences = await SharedPreferences.getInstance();
  });

  test(
    'pending web callback is handled before a stale saved credential',
    () async {
      final events = <String>[];
      final store = _MemoryCredentialStore(
        value: '{"stale":true}',
        onRead: () => events.add('saved-read'),
      );
      final controller = AuthController(
        _config,
        preferences,
        credentialStore: store,
        pendingRedirectDetector: () => true,
        pendingRedirectRestorer: () async {
          events.add('redirect');
          return null;
        },
      );

      await controller.initialize();

      expect(events, ['redirect']);
      expect(store.readCount, 0);
      expect(controller.status, AuthStatus.signedOut);
    },
  );

  test(
    'invalid saved credential is deleted and cold start stays signed out',
    () async {
      await preferences.setString(
        'pl_cache_dialogs_v1',
        'previous-account-data',
      );
      await preferences.setString(
        'pl_cache_utterances_dialog-1',
        'previous-account-data',
      );
      final store = _MemoryCredentialStore(value: 'not-json');
      final controller = AuthController(
        _config,
        preferences,
        credentialStore: store,
        pendingRedirectDetector: () => false,
        pendingRedirectRestorer: () async => throw StateError(
          'issuer discovery must not run without a callback',
        ),
      );

      await controller.initialize();

      expect(store.readCount, 1);
      expect(store.deleteCount, 1);
      expect(store.value, isNull);
      expect(controller.status, AuthStatus.signedOut);
      expect(controller.error, isNull);
      expect(preferences.getString('pl_cache_dialogs_v1'), isNull);
      expect(preferences.getString('pl_cache_utterances_dialog-1'), isNull);
    },
  );

  test('signed-out cold start does not require issuer discovery', () async {
    var callbackHandlerCalled = false;
    final controller = AuthController(
      _config,
      preferences,
      credentialStore: _MemoryCredentialStore(),
      pendingRedirectDetector: () => false,
      pendingRedirectRestorer: () async {
        callbackHandlerCalled = true;
        return null;
      },
    );

    await controller.initialize();

    expect(callbackHandlerCalled, isFalse);
    expect(controller.status, AuthStatus.signedOut);
  });

  test(
    'new sign-in waits until previous credential cleanup finishes',
    () async {
      final cleanup = Completer<void>();
      final store = _DelayedDeleteStore(cleanup.future);
      final controller = AuthController(
        const AppConfig(
          apiBaseUrl: 'https://api.example.test',
          issuerUrl: 'https://id.example.test',
          webClientId: 'web',
          mobileClientId: 'mobile',
          demoMode: true,
          devUser: '',
          allowInsecureLocalHttp: false,
        ),
        preferences,
        credentialStore: store,
      );
      await controller.signIn('oidc');
      final logout = controller.signOut();
      final login = controller.signIn('oidc');
      await Future<void>.delayed(Duration.zero);
      expect(controller.status, AuthStatus.signedOut);
      cleanup.complete();
      await Future.wait([logout, login]);
      expect(controller.status, AuthStatus.signedIn);
      expect(preferences.getBool('pl_demo_signed_in'), isTrue);
    },
  );

  test('sign-out clears REST caches without touching preferences', () async {
    await preferences.setString('pl_cache_dialogs_v1', 'previous-account-data');
    await preferences.setString('unrelated_preference', 'keep');
    final controller = AuthController(
      _config,
      preferences,
      credentialStore: _MemoryCredentialStore(),
      pendingRedirectDetector: () => false,
    );

    await controller.signOut();

    expect(preferences.getString('pl_cache_dialogs_v1'), isNull);
    expect(preferences.getString('unrelated_preference'), 'keep');
  });
}

const _config = AppConfig(
  apiBaseUrl: 'https://api.example.test',
  issuerUrl: 'https://id.example.test/realms/app',
  webClientId: 'pretty-listener-web',
  mobileClientId: 'pretty-listener-mobile',
  demoMode: false,
  devUser: '',
  allowInsecureLocalHttp: false,
);

class _MemoryCredentialStore implements CredentialStore {
  _MemoryCredentialStore({this.value, this.onRead});

  String? value;
  final void Function()? onRead;
  int readCount = 0;
  int deleteCount = 0;

  @override
  Future<String?> read(String key) async {
    readCount += 1;
    onRead?.call();
    return value;
  }

  @override
  Future<void> write(String key, String value) async {
    this.value = value;
  }

  @override
  Future<void> delete(String key) async {
    deleteCount += 1;
    value = null;
  }
}

class _DelayedDeleteStore extends _MemoryCredentialStore {
  _DelayedDeleteStore(this.cleanup);
  final Future<void> cleanup;
  @override
  Future<void> delete(String key) async {
    await cleanup;
    await super.delete(key);
  }
}
