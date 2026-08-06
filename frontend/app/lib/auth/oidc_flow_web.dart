import 'dart:async';
import 'dart:convert';
import 'dart:js_interop';
import 'dart:math';

import 'package:openid_client/openid_client.dart';
import 'package:web/web.dart' hide Client, Credential;

const _stateKey = 'pl_oidc_state';
const _verifierKey = 'pl_oidc_verifier';
const _callbackKey = 'pl_oidc_callback';

String _secureValue(int bytes) {
  final random = Random.secure();
  final values = List<int>.generate(bytes, (_) => random.nextInt(256));
  return base64UrlEncode(values).replaceAll('=', '');
}

Uri _callbackUri() {
  final current = Uri.base;
  return current.replace(queryParameters: const {}, fragment: '');
}

Future<Credential?> restoreOidcRedirect(
  Client client, {
  required List<String> scopes,
}) async {
  final current = Uri.base;
  if (!current.queryParameters.containsKey('code')) return null;

  final state = window.sessionStorage.getItem(_stateKey);
  final verifier = window.sessionStorage.getItem(_verifierKey);
  final callbackValue = window.sessionStorage.getItem(_callbackKey);
  if (state == null || verifier == null || callbackValue == null) {
    throw StateError('The sign-in transaction has expired. Please try again.');
  }

  final callback = Uri.parse(callbackValue);
  final flow = Flow.authorizationCodeWithPKCE(
    client,
    state: state,
    codeVerifier: verifier,
    scopes: scopes,
  )..redirectUri = callback;
  final credential = await flow.callback(current.queryParameters);

  window.sessionStorage.removeItem(_stateKey);
  window.sessionStorage.removeItem(_verifierKey);
  window.sessionStorage.removeItem(_callbackKey);
  window.history.replaceState(''.toJS, '', callback.toString());
  return credential;
}

Future<Credential> runOidcLogin(
  Client client, {
  required List<String> scopes,
  required String provider,
}) async {
  final state = _secureValue(24);
  final verifier = _secureValue(48);
  final callback = _callbackUri();
  final flow = Flow.authorizationCodeWithPKCE(
    client,
    state: state,
    codeVerifier: verifier,
    scopes: scopes,
    additionalParameters: provider == 'oidc'
        ? const {}
        : {'kc_idp_hint': provider},
  )..redirectUri = callback;

  window.sessionStorage.setItem(_stateKey, state);
  window.sessionStorage.setItem(_verifierKey, verifier);
  window.sessionStorage.setItem(_callbackKey, callback.toString());
  window.location.href = flow.authenticationUri.toString();
  return Completer<Credential>().future;
}

Future<void> runOidcLogout(Credential credential) async {
  final uri = credential.generateLogoutUrl(redirectUri: _callbackUri());
  if (uri != null) window.location.href = uri.toString();
}
