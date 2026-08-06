import 'package:flutter_secure_storage/flutter_secure_storage.dart';

import 'credential_store_base.dart';

CredentialStore createCredentialStore(FlutterSecureStorage secureStorage) {
  return SecureCredentialStore(secureStorage);
}

class SecureCredentialStore implements CredentialStore {
  SecureCredentialStore(this._storage);

  final FlutterSecureStorage _storage;

  @override
  Future<String?> read(String key) => _storage.read(key: key);

  @override
  Future<void> write(String key, String value) {
    return _storage.write(key: key, value: value);
  }

  @override
  Future<void> delete(String key) => _storage.delete(key: key);
}
