import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pretty_listener/auth/auth_controller.dart';
import 'package:pretty_listener/auth/credential_store.dart';
import 'package:pretty_listener/core/app_config.dart';
import 'package:pretty_listener/data/pretty_listener_repository.dart';
import 'package:pretty_listener/models/models.dart';
import 'package:pretty_listener/state/app_state.dart';
import 'package:shared_preferences/shared_preferences.dart';

const config = AppConfig(
  apiBaseUrl: 'https://api.example.test',
  issuerUrl: 'https://id.example.test',
  webClientId: 'web',
  mobileClientId: 'mobile',
  demoMode: false,
  devUser: '',
  allowInsecureLocalHttp: false,
);

class _Auth extends AuthController {
  _Auth(SharedPreferences preferences)
    : super(config, preferences, credentialStore: _Store());
  AppUser? current;
  @override
  AppUser? get user => current;
  void account(String? id) {
    current = id == null
        ? null
        : AppUser(id: id, name: id, email: '', provider: 'test');
    notifyListeners();
  }
}

class _Store implements CredentialStore {
  @override
  Future<String?> read(String key) async => null;
  @override
  Future<void> write(String key, String value) async {}
  @override
  Future<void> delete(String key) async {}
}

class _Repository implements PrettyListenerRepository {
  _Repository(this.auth);
  final _Auth auth;
  int calls = 0;
  @override
  Future<List<ConversationDialog>> listDialogs() async {
    calls++;
    return [
      ConversationDialog(
        id: 'dialog',
        title: auth.user!.id,
        startedAt: DateTime(2026),
        updatedAt: DateTime(2026),
      ),
    ];
  }

  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

void main() {
  test(
    'account switch refreshes cached dialogs without restarting the process',
    () async {
      SharedPreferences.setMockInitialValues({});
      final preferences = await SharedPreferences.getInstance();
      final auth = _Auth(preferences)..account('Alice');
      final repository = _Repository(auth);
      final container = ProviderContainer(
        overrides: [
          authControllerProvider.overrideWith((ref) => auth),
          repositoryProvider.overrideWithValue(repository),
        ],
      );
      addTearDown(container.dispose);
      expect(
        (await container.read(dialogsProvider.future)).single.title,
        'Alice',
      );
      auth.account(null);
      auth.account('Bob');
      expect(
        (await container.read(dialogsProvider.future)).single.title,
        'Bob',
      );
      expect(repository.calls, 2);
    },
  );
  test('account changes dispose the old REST repository', () async {
    SharedPreferences.setMockInitialValues({});
    final preferences = await SharedPreferences.getInstance();
    final auth = _Auth(preferences)..account('Alice');
    final container = ProviderContainer(
      overrides: [
        appConfigProvider.overrideWithValue(config),
        sharedPreferencesProvider.overrideWithValue(preferences),
        authControllerProvider.overrideWith((ref) => auth),
      ],
    );
    addTearDown(container.dispose);
    final first = container.read(repositoryProvider);
    auth.account('Bob');
    expect(container.read(repositoryProvider), isNot(same(first)));
  });
}
