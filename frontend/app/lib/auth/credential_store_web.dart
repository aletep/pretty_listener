import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:web/web.dart';

import 'credential_store_base.dart';

CredentialStore createCredentialStore(FlutterSecureStorage secureStorage) {
  return WebCredentialStore(secureStorage);
}

class WebCredentialStore implements CredentialStore {
  WebCredentialStore(this._secureStorage);

  final FlutterSecureStorage _secureStorage;

  @override
  Future<String?> read(String key) async {
    if (window.isSecureContext) return _secureStorage.read(key: key);
    return window.sessionStorage.getItem(key);
  }

  @override
  Future<void> write(String key, String value) async {
    if (window.isSecureContext) {
      await _secureStorage.write(key: key, value: value);
      return;
    }
    window.sessionStorage.setItem(key, value);
  }

  @override
  Future<void> delete(String key) async {
    if (window.isSecureContext) {
      await _secureStorage.delete(key: key);
      return;
    }
    window.sessionStorage.removeItem(key);
  }
}
