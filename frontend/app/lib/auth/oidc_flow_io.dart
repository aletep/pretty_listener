import 'dart:io';

import 'package:openid_client/openid_client.dart';
import 'package:openid_client/openid_client_io.dart' as io;
import 'package:url_launcher/url_launcher.dart';

bool hasPendingOidcRedirect() => false;

Future<Credential?> restoreOidcRedirect(
  Client client, {
  required List<String> scopes,
}) async {
  return null;
}

Future<Credential> runOidcLogin(
  Client client, {
  required List<String> scopes,
  required String provider,
}) async {
  const port = 43871;
  final flow = Flow.authorizationCodeWithPKCE(
    client,
    scopes: scopes,
    additionalParameters: provider == 'oidc'
        ? const {}
        : {'kc_idp_hint': provider},
  )..redirectUri = Uri.parse('http://127.0.0.1:$port/');

  final authenticator = io.Authenticator.fromFlow(
    flow,
    redirectMessage:
        'Pretty Listener sign-in complete. You can return to the app.',
    urlLancher: (url) async {
      final uri = Uri.parse(url);
      if (!await launchUrl(uri, mode: LaunchMode.externalApplication)) {
        throw StateError('Could not open the system browser.');
      }
    },
  );
  final credential = await authenticator.authorize();
  if (Platform.isAndroid || Platform.isIOS) {
    await closeInAppWebView();
  }
  return credential;
}

Future<void> runOidcLogout(Credential credential) async {
  final uri = credential.generateLogoutUrl();
  if (uri != null) {
    await launchUrl(uri, mode: LaunchMode.externalApplication);
  }
}
