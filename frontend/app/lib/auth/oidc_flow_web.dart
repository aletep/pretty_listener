import 'dart:async';
import 'dart:convert';
import 'dart:js_interop';
import 'dart:math';

import 'package:openid_client/openid_client.dart';
import 'package:web/web.dart' hide Client, Credential;

const _stateKey = 'pl_oidc_state';
const _verifierKey = 'pl_oidc_verifier';
const _callbackKey = 'pl_oidc_callback';
const _returnToKey = 'pl_oidc_return_to';

String _secureValue(int bytes) {
  final random = Random.secure();
  final values = List<int>.generate(bytes, (_) => random.nextInt(256));
  return base64UrlEncode(values).replaceAll('=', '');
}

Uri _callbackUri() {
  final current = Uri.base;
  return Uri(
    scheme: current.scheme,
    host: current.host,
    port: current.hasPort ? current.port : null,
    path: current.path,
  );
}

String? _safeReturnTo(String? value) {
  if (value == null || !value.startsWith('/') || value.startsWith('//')) {
    return null;
  }
  final target = Uri.tryParse(value);
  if (target == null || target.hasScheme || target.hasAuthority) return null;
  return target.toString();
}

bool hasPendingOidcRedirect() {
  final parameters = Uri.base.queryParameters;
  return parameters.containsKey('code') || parameters.containsKey('error');
}

Future<Credential?> restoreOidcRedirect(
  Client client, {
  required List<String> scopes,
}) async {
  final current = Uri.base;
  if (!hasPendingOidcRedirect()) return null;

  final state = window.sessionStorage.getItem(_stateKey);
  final verifier = window.sessionStorage.getItem(_verifierKey);
  final callbackValue = window.sessionStorage.getItem(_callbackKey);
  final returnTo = _safeReturnTo(window.sessionStorage.getItem(_returnToKey));
  final cleanCurrent = _callbackUri();
  Uri? callback;
  if (callbackValue != null) {
    callback = Uri.tryParse(callbackValue);
    if (callback == null ||
        !callback.hasScheme ||
        callback.host.isEmpty ||
        callback.origin != cleanCurrent.origin ||
        callback.path != cleanCurrent.path ||
        callback.hasQuery ||
        callback.hasFragment) {
      callback = null;
    }
  }
  try {
    if (state == null || verifier == null || callback == null) {
      throw StateError(
        'The sign-in transaction has expired. Please try again.',
      );
    }
    final flow = Flow.authorizationCodeWithPKCE(
      client,
      state: state,
      codeVerifier: verifier,
      scopes: scopes,
    )..redirectUri = callback;
    return await flow.callback(current.queryParameters);
  } finally {
    window.sessionStorage.removeItem(_stateKey);
    window.sessionStorage.removeItem(_verifierKey);
    window.sessionStorage.removeItem(_callbackKey);
    window.sessionStorage.removeItem(_returnToKey);
    final restoredLocation = returnTo == null
        ? (callback ?? cleanCurrent)
        : (callback ?? cleanCurrent).replace(
            queryParameters: {'from': returnTo},
          );
    window.history.replaceState(''.toJS, '', restoredLocation.toString());
  }
}

Future<Credential> runOidcLogin(
  Client client, {
  required List<String> scopes,
  required String provider,
}) async {
  final state = _secureValue(24);
  final verifier = _secureValue(48);
  final callback = _callbackUri();
  final returnTo = _safeReturnTo(Uri.base.queryParameters['from']);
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
  if (returnTo == null) {
    window.sessionStorage.removeItem(_returnToKey);
  } else {
    window.sessionStorage.setItem(_returnToKey, returnTo);
  }
  window.location.href = flow.authenticationUri.toString();
  return Completer<Credential>().future;
}

Future<void> runOidcLogout(Credential credential) async {
  final uri = credential.generateLogoutUrl(redirectUri: _callbackUri());
  if (uri != null) window.location.href = uri.toString();
}
