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
    this.buildSourceRevision = '',
    this.googleIdentityProviderEnabled = false,
    this.yandexIdentityProviderEnabled = false,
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
        defaultValue: 'pretty-listener-mobile',
      ),
      demoMode: bool.fromEnvironment('DEMO_MODE', defaultValue: true),
      devUser: String.fromEnvironment('DEV_USER'),
      allowInsecureLocalHttp: bool.fromEnvironment('ALLOW_INSECURE_LOCAL_HTTP'),
      buildSourceRevision: String.fromEnvironment('BUILD_SOURCE_REVISION'),
      googleIdentityProviderEnabled: bool.fromEnvironment(
        'OIDC_GOOGLE_ENABLED',
      ),
      yandexIdentityProviderEnabled: bool.fromEnvironment(
        'OIDC_YANDEX_ENABLED',
      ),
    );
  }

  final String apiBaseUrl;
  final String issuerUrl;
  final String webClientId;
  final String mobileClientId;
  final bool demoMode;
  final String devUser;
  final bool allowInsecureLocalHttp;
  final String buildSourceRevision;
  final bool googleIdentityProviderEnabled;
  final bool yandexIdentityProviderEnabled;

  bool get usesDevelopmentHeader => !demoMode && devUser.isNotEmpty;

  void validateForProduction({
    bool releaseMode = kReleaseMode,
    bool web = kIsWeb,
  }) {
    if (!releaseMode) return;
    if (demoMode) {
      throw StateError(
        'Release builds require DEMO_MODE=false. Use a debug or profile build for demo previews.',
      );
    }
    if (devUser.trim().isNotEmpty) {
      throw StateError('Release builds must not enable the DEV_USER bypass.');
    }
    if (!RegExp(
      r'^(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})$',
    ).hasMatch(buildSourceRevision.trim())) {
      throw StateError('Release builds require a full BUILD_SOURCE_REVISION.');
    }
    final api = Uri.tryParse(apiBaseUrl);
    final issuer = Uri.tryParse(issuerUrl);
    if (api == null ||
        issuer == null ||
        api.host.isEmpty ||
        issuer.host.isEmpty) {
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
    final clientId = web ? webClientId.trim() : mobileClientId.trim();
    if (clientId.isEmpty) {
      throw StateError('The release OIDC client ID must not be empty.');
    }
    if (!web && clientId != 'pretty-listener-mobile') {
      throw StateError(
        'Native releases require the dedicated pretty-listener-mobile OIDC client.',
      );
    }
  }

  static bool _isPrivateHost(String value) {
    final host = value.toLowerCase();
    if (host == 'localhost' || host == '::1') return true;
    final labels = host.split('.');
    if (labels.length == 4) return _isPrivateIpv4(labels);
    // nip.io is used by the documented LAN deployment. Only accept the four
    // labels immediately preceding its suffix; arbitrary hostnames merely
    // containing a private-looking address must not bypass the HTTPS gate.
    if (labels.length >= 6 &&
        labels[labels.length - 2] == 'nip' &&
        labels.last == 'io') {
      return _isPrivateIpv4(
        labels.sublist(labels.length - 6, labels.length - 2),
      );
    }
    return false;
  }

  static bool _isPrivateIpv4(List<String> labels) {
    if (labels.length != 4) return false;
    final octets = labels.map(int.tryParse).toList(growable: false);
    if (octets.any((part) => part == null || part < 0 || part > 255)) {
      return false;
    }
    final first = octets[0]!;
    final second = octets[1]!;
    return first == 10 ||
        first == 127 ||
        (first == 192 && second == 168) ||
        (first == 172 && second >= 16 && second <= 31);
  }
}
