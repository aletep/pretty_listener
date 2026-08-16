import 'package:flutter_test/flutter_test.dart';
import 'package:pretty_listener/core/app_config.dart';

void main() {
  AppConfig config({
    required String api,
    required String issuer,
    bool allowInsecureLocalHttp = false,
    String mobileClientId = 'pretty-listener-mobile',
    String buildSourceRevision = '0123456789abcdef0123456789abcdef01234567',
    String devUser = '',
  }) => AppConfig(
    apiBaseUrl: api,
    issuerUrl: issuer,
    webClientId: 'web',
    mobileClientId: mobileClientId,
    demoMode: false,
    devUser: devUser,
    allowInsecureLocalHttp: allowInsecureLocalHttp,
    buildSourceRevision: buildSourceRevision,
  );

  test('release endpoints accept HTTPS', () {
    expect(
      () => config(
        api: 'https://api.example.com',
        issuer: 'https://id.example.com/realms/app',
      ).validateForProduction(releaseMode: true),
      returnsNormally,
    );
  });

  test('external identity providers are fail-closed by default', () {
    final release = config(
      api: 'https://api.example.com',
      issuer: 'https://id.example.com/realms/app',
    );

    expect(release.googleIdentityProviderEnabled, isFalse);
    expect(release.yandexIdentityProviderEnabled, isFalse);
  });

  test('release builds reject demo mode', () {
    final demo = AppConfig(
      apiBaseUrl: 'https://api.example.com',
      issuerUrl: 'https://id.example.com/realms/app',
      webClientId: 'web',
      mobileClientId: 'pretty-listener-mobile',
      demoMode: true,
      devUser: '',
      allowInsecureLocalHttp: false,
      buildSourceRevision: '0123456789abcdef0123456789abcdef01234567',
    );
    expect(
      () => demo.validateForProduction(releaseMode: true),
      throwsStateError,
    );
  });

  test('native release requires the dedicated mobile OIDC client', () {
    final desktopClient = AppConfig(
      apiBaseUrl: 'https://api.example.com',
      issuerUrl: 'https://id.example.com/realms/app',
      webClientId: 'web',
      mobileClientId: 'pretty-listener-desktop',
      demoMode: false,
      devUser: '',
      allowInsecureLocalHttp: false,
      buildSourceRevision: '0123456789abcdef0123456789abcdef01234567',
    );
    expect(
      () => desktopClient.validateForProduction(releaseMode: true, web: false),
      throwsStateError,
    );
  });

  test('native release accepts the dedicated mobile OIDC client', () {
    final mobileClient = AppConfig(
      apiBaseUrl: 'https://api.example.com',
      issuerUrl: 'https://id.example.com/realms/app',
      webClientId: 'web',
      mobileClientId: 'pretty-listener-mobile',
      demoMode: false,
      devUser: '',
      allowInsecureLocalHttp: false,
      buildSourceRevision: '0123456789abcdef0123456789abcdef01234567',
    );
    expect(
      () => mobileClient.validateForProduction(releaseMode: true, web: false),
      returnsNormally,
    );
  });

  test('release endpoints reject public HTTP even with LAN override', () {
    expect(
      () => config(
        api: 'http://api.example.com',
        issuer: 'http://id.example.com/realms/app',
        allowInsecureLocalHttp: true,
      ).validateForProduction(releaseMode: true),
      throwsStateError,
    );
  });

  test('release builds require source provenance and reject DEV_USER', () {
    expect(
      () => config(
        api: 'https://api.example.com',
        issuer: 'https://id.example.com/realms/app',
        buildSourceRevision: '',
      ).validateForProduction(releaseMode: true),
      throwsStateError,
    );
    expect(
      () => config(
        api: 'https://api.example.com',
        issuer: 'https://id.example.com/realms/app',
        devUser: 'release-bypass',
      ).validateForProduction(releaseMode: true),
      throwsStateError,
    );
  });

  test('LAN override does not accept a hostname containing a private IP', () {
    expect(
      () => config(
        api: 'http://evil.10.0.0.1.example.com',
        issuer: 'http://evil.10.0.0.1.example.com/realms/app',
        allowInsecureLocalHttp: true,
      ).validateForProduction(releaseMode: true),
      throwsStateError,
    );
  });

  test('release endpoints require an explicit override for private HTTP', () {
    final local = config(
      api: 'http://pretty-listener.192.168.0.237.nip.io:8080',
      issuer:
          'http://auth.pretty-listener.192.168.0.237.nip.io:8080/realms/pretty-listener',
    );
    expect(
      () => local.validateForProduction(releaseMode: true),
      throwsStateError,
    );
  });

  test('explicit private-LAN HTTP is accepted for local releases', () {
    final local = config(
      api: 'http://pretty-listener.192.168.0.237.nip.io:8080',
      issuer:
          'http://auth.pretty-listener.192.168.0.237.nip.io:8080/realms/pretty-listener',
      allowInsecureLocalHttp: true,
    );
    expect(
      () => local.validateForProduction(releaseMode: true),
      returnsNormally,
    );
  });
}
