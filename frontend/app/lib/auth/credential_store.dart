import 'package:flutter_secure_storage/flutter_secure_storage.dart';

import 'credential_store_base.dart';
import 'credential_store_io.dart'
    if (dart.library.js_interop) 'credential_store_web.dart'
    as implementation;

export 'credential_store_base.dart';

CredentialStore createCredentialStore(FlutterSecureStorage secureStorage) {
  return implementation.createCredentialStore(secureStorage);
}
