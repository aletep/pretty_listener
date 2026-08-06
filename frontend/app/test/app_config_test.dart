import 'package:flutter_test/flutter_test.dart';
import 'package:pretty_listener/core/app_config.dart';

void main() {
  AppConfig config({
    required String api,
    required String issuer,
    bool allowInsecureLocalHttp = false,
  }) => AppConfig(
    apiBaseUrl: api,
    issuerUrl: issuer,
    webClientId: 'web',
    mobileClientId: 'mobile',
    demoMode: false,
    devUser: '',
    allowInsecureLocalHttp: allowInsecureLocalHttp,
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

  test('release endpoints require an explicit override for private HTTP', () {
    final local = config(
      api: 'http://pretty-listener.192.168.0.237.nip.io:10080',
      issuer:
          'http://auth.pretty-listener.192.168.0.237.nip.io:10080/realms/pretty-listener',
    );
    expect(
      () => local.validateForProduction(releaseMode: true),
      throwsStateError,
    );
  });

  test('explicit private-LAN HTTP is accepted for local releases', () {
    final local = config(
      api: 'http://pretty-listener.192.168.0.237.nip.io:10080',
      issuer:
          'http://auth.pretty-listener.192.168.0.237.nip.io:10080/realms/pretty-listener',
      allowInsecureLocalHttp: true,
    );
    expect(
      () => local.validateForProduction(releaseMode: true),
      returnsNormally,
    );
  });
}
