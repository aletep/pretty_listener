import 'dart:convert';

import 'package:flutter/foundation.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:openid_client/openid_client.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../core/app_config.dart';
import '../models/models.dart';
import 'credential_store.dart';
import 'oidc_flow.dart';

enum AuthStatus { checking, signedOut, signingIn, signedIn, failed }

class AuthController extends ChangeNotifier {
  AuthController(
    this._config,
    this._preferences, {
    FlutterSecureStorage? secureStorage,
  }) : _credentialStore = createCredentialStore(
         secureStorage ?? const FlutterSecureStorage(),
       );

  static const _credentialKey = 'pl_oidc_credential';
  static const _demoSignedInKey = 'pl_demo_signed_in';
  static const _scopes = ['openid', 'profile', 'email', 'offline_access'];

  final AppConfig _config;
  final SharedPreferences _preferences;
  final CredentialStore _credentialStore;

  AuthStatus _status = AuthStatus.checking;
  AppUser? _user;
  Credential? _credential;
  String? _error;

  AuthStatus get status => _status;
  AppUser? get user => _user;
  String? get error => _error;
  bool get isAuthenticated => _status == AuthStatus.signedIn && _user != null;
  bool get isDemo => _config.demoMode;

  Future<void> initialize() async {
    _status = AuthStatus.checking;
    notifyListeners();
    try {
      if (_config.demoMode) {
        if (_preferences.getBool(_demoSignedInKey) == true) {
          _user = _demoUser('preview');
          _status = AuthStatus.signedIn;
        } else {
          _status = AuthStatus.signedOut;
        }
        notifyListeners();
        return;
      }

      if (_config.usesDevelopmentHeader) {
        _user = AppUser(
          id: _config.devUser,
          name: _config.devUser,
          email: '${_config.devUser}@local.test',
          provider: 'development',
        );
        _status = AuthStatus.signedIn;
        notifyListeners();
        return;
      }

      final saved = await _credentialStore.read(_credentialKey);
      if (saved != null) {
        _credential = Credential.fromJson(
          Map<String, dynamic>.from(jsonDecode(saved) as Map),
        );
        await _loadUser(_credential!);
        _status = AuthStatus.signedIn;
        notifyListeners();
        return;
      }

      final client = await _discoverClient();
      final redirectCredential = await restoreOidcRedirect(
        client,
        scopes: _scopes,
      );
      if (redirectCredential != null) {
        await _acceptCredential(redirectCredential, 'oidc');
      } else {
        _status = AuthStatus.signedOut;
      }
    } catch (error) {
      _error = error.toString();
      _status = AuthStatus.signedOut;
    }
    notifyListeners();
  }

  Future<void> signIn(String provider) async {
    if (_status == AuthStatus.signingIn) return;
    _status = AuthStatus.signingIn;
    _error = null;
    notifyListeners();
    try {
      if (_config.demoMode) {
        await _preferences.setBool(_demoSignedInKey, true);
        _user = _demoUser(provider);
        _status = AuthStatus.signedIn;
      } else {
        final client = await _discoverClient();
        final credential = await runOidcLogin(
          client,
          scopes: _scopes,
          provider: provider,
        );
        await _acceptCredential(credential, provider);
      }
    } catch (error) {
      _error = error.toString();
      _status = AuthStatus.failed;
    }
    notifyListeners();
  }

  Future<void> signOut() async {
    final credential = _credential;
    _credential = null;
    _user = null;
    _error = null;
    await _preferences.remove(_demoSignedInKey);
    await _credentialStore.delete(_credentialKey);
    _status = AuthStatus.signedOut;
    notifyListeners();
    if (credential != null) {
      try {
        await credential.revoke();
        await runOidcLogout(credential);
      } catch (_) {
        // Local sign-out remains complete even when the issuer is unavailable.
      }
    }
  }

  Future<String?> accessToken() async {
    final credential = _credential;
    if (credential == null) return null;
    final response = await credential.getTokenResponse();
    await _credentialStore.write(
      _credentialKey,
      jsonEncode(credential.toJson()),
    );
    return response.accessToken;
  }

  Future<Client> _discoverClient() async {
    final issuer = await Issuer.discover(Uri.parse(_config.issuerUrl));
    final clientId = kIsWeb ? _config.webClientId : _config.mobileClientId;
    return Client(issuer, clientId);
  }

  Future<void> _acceptCredential(Credential credential, String provider) async {
    _credential = credential;
    await _loadUser(credential, provider: provider);
    await _credentialStore.write(
      _credentialKey,
      jsonEncode(credential.toJson()),
    );
    _status = AuthStatus.signedIn;
  }

  Future<void> _loadUser(
    Credential credential, {
    String provider = 'oidc',
  }) async {
    final info = await credential.getUserInfo();
    _user = AppUser(
      id: info.subject,
      name:
          info.name ??
          info.preferredUsername ??
          info.email ??
          'Pretty Listener',
      email: info.email ?? '',
      provider: provider,
      avatarUrl: info.picture?.toString(),
    );
  }

  AppUser _demoUser(String provider) => AppUser(
    id: 'preview-user',
    name: 'Alex Morgan',
    email: 'alex@example.com',
    provider: provider,
    isDemo: true,
  );
}
