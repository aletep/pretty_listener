import 'package:flutter/foundation.dart';

@immutable
class AppConfig {
  const AppConfig({
    required this.apiBaseUrl,
    required this.issuerUrl,
    required this.webClientId,
    required this.mobileClientId,
    required this.demoMode,
    required this.devUser,
    required this.allowInsecureLocalHttp,
  });

  factory AppConfig.fromEnvironment() {
    return const AppConfig(
      apiBaseUrl: String.fromEnvironment(
        'API_BASE_URL',
        defaultValue: 'http://localhost:8000',
      ),
      issuerUrl: String.fromEnvironment(
        'OIDC_ISSUER',
        defaultValue: 'http://localhost:8080/realms/pretty-listener',
      ),
      webClientId: String.fromEnvironment(
        'OIDC_WEB_CLIENT_ID',
        defaultValue: 'pretty-listener-web',
      ),
      mobileClientId: String.fromEnvironment(
        'OIDC_MOBILE_CLIENT_ID',
        defaultValue: 'pretty-listener-desktop',
      ),
      demoMode: bool.fromEnvironment('DEMO_MODE', defaultValue: true),
      devUser: String.fromEnvironment('DEV_USER'),
      allowInsecureLocalHttp: bool.fromEnvironment('ALLOW_INSECURE_LOCAL_HTTP'),
    );
  }

  final String apiBaseUrl;
  final String issuerUrl;
  final String webClientId;
  final String mobileClientId;
  final bool demoMode;
  final String devUser;
  final bool allowInsecureLocalHttp;

  bool get usesDevelopmentHeader => !demoMode && devUser.isNotEmpty;

  void validateForProduction({bool releaseMode = kReleaseMode}) {
    if (demoMode || !releaseMode) return;
    final api = Uri.tryParse(apiBaseUrl);
    final issuer = Uri.tryParse(issuerUrl);
    if (api == null || issuer == null) {
      throw StateError('Invalid API_BASE_URL or OIDC_ISSUER.');
    }
    for (final endpoint in [api, issuer]) {
      if (endpoint.scheme == 'https') continue;
      if (endpoint.scheme != 'http' ||
          !allowInsecureLocalHttp ||
          !_isPrivateHost(endpoint.host)) {
        throw StateError(
          'Release endpoints must use HTTPS unless private-LAN HTTP is explicitly enabled.',
        );
      }
    }
  }

  static bool _isPrivateHost(String value) {
    final host = value.toLowerCase();
    if (host == 'localhost' || host == '::1') return true;
    final labels = host.split('.');
    for (var index = 0; index + 3 < labels.length; index++) {
      final octets = labels
          .sublist(index, index + 4)
          .map(int.tryParse)
          .toList(growable: false);
      if (octets.any((part) => part == null || part < 0 || part > 255)) {
        continue;
      }
      final first = octets[0]!;
      final second = octets[1]!;
      if (first == 10 ||
          first == 127 ||
          (first == 192 && second == 168) ||
          (first == 172 && second >= 16 && second <= 31)) {
        return true;
      }
    }
    return false;
  }
}
