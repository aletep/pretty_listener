import java.net.URI
import java.nio.charset.StandardCharsets
import java.util.Base64

plugins {
    id("com.android.application")
    // The Flutter Gradle Plugin must be applied after the Android and Kotlin Gradle plugins.
    id("dev.flutter.flutter-gradle-plugin")
}

fun decodeDartDefines(raw: String?): Map<String, String> {
    if (raw.isNullOrBlank()) return emptyMap()
    return raw.split(',').associate { encoded ->
        val decoded = try {
            String(Base64.getDecoder().decode(encoded), StandardCharsets.UTF_8)
        } catch (error: IllegalArgumentException) {
            throw GradleException("Invalid base64 value in dart-defines", error)
        }
        val separator = decoded.indexOf('=')
        if (separator <= 0) {
            throw GradleException("Invalid KEY=value entry in dart-defines")
        }
        decoded.substring(0, separator) to decoded.substring(separator + 1)
    }
}

fun isAddressOrLocalHost(host: String): Boolean {
    if (host == "localhost" || host == "::1" || host.endsWith(".localhost")) return true
    val octets = host.split('.').map(String::toIntOrNull)
    return ':' in host || (octets.size == 4 && octets.all { it != null && it in 0..255 })
}

fun isPublicProductionEndpoint(value: String, requiredPathSuffix: String): Boolean = try {
    val uri = URI(value)
    val host = uri.host?.lowercase().orEmpty()
    val path = uri.path.trimEnd('/')
    val forbiddenMarkers = listOf(
        "localhost",
        "release-preflight",
        "release-smoke",
        ".example",
        ".invalid",
        ".local",
        ".test",
    )
    value == value.trim() &&
        !value.endsWith('/') &&
        uri.scheme.equals("https", ignoreCase = true) &&
        host.isNotBlank() &&
        '.' in host &&
        !isAddressOrLocalHost(host) &&
        forbiddenMarkers.none(host::contains) &&
        uri.userInfo == null &&
        uri.rawQuery == null &&
        uri.rawFragment == null &&
        uri.port in listOf(-1, 443) &&
        '%' !in uri.rawPath &&
        !uri.rawPath.contains("//") &&
        path.endsWith(requiredPathSuffix)
} catch (_: Exception) {
    false
}

val dartDefines = decodeDartDefines(providers.gradleProperty("dart-defines").orNull)
val releaseApiBaseUrl = dartDefines["API_BASE_URL"] ?: "http://localhost:8000"
val releaseOidcIssuer =
    dartDefines["OIDC_ISSUER"] ?: "http://localhost:8080/realms/pretty-listener"
val releaseMobileClientId =
    dartDefines["OIDC_MOBILE_CLIENT_ID"] ?: "pretty-listener-mobile"
val releaseDemoMode = dartDefines["DEMO_MODE"] ?: "true"
val releaseDevUser = dartDefines["DEV_USER"] ?: ""
val releaseSourceRevision = dartDefines["BUILD_SOURCE_REVISION"] ?: ""

val releaseStorePath = System.getenv("PRETTY_LISTENER_ANDROID_KEYSTORE")
val releaseStorePassword = System.getenv("PRETTY_LISTENER_ANDROID_STORE_PASSWORD")
val releaseKeyAlias = System.getenv("PRETTY_LISTENER_ANDROID_KEY_ALIAS")
val releaseKeyPassword = System.getenv("PRETTY_LISTENER_ANDROID_KEY_PASSWORD")
val allowDebugReleaseSigning =
    System.getenv("PRETTY_LISTENER_ALLOW_DEBUG_RELEASE_SIGNING")
        ?.equals("true", ignoreCase = true) == true
val releaseSigningValues = listOf(
    releaseStorePath,
    releaseStorePassword,
    releaseKeyAlias,
    releaseKeyPassword,
)
val hasReleaseSigning = releaseSigningValues.all { !it.isNullOrBlank() }
if (!hasReleaseSigning && releaseSigningValues.any { !it.isNullOrBlank() }) {
    throw GradleException("Android release signing variables must be provided together.")
}

android {
    namespace = "com.prettylistener.pretty_listener"
    compileSdk = flutter.compileSdkVersion
    ndkVersion = flutter.ndkVersion

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    defaultConfig {
        applicationId = "com.prettylistener.pretty_listener"
        minSdk = 24
        targetSdk = flutter.targetSdkVersion
        versionCode = flutter.versionCode
        versionName = flutter.versionName
        manifestPlaceholders["prettyListenerApiBaseUrl"] = releaseApiBaseUrl
        manifestPlaceholders["prettyListenerOidcIssuer"] = releaseOidcIssuer
        manifestPlaceholders["prettyListenerOidcMobileClientId"] = releaseMobileClientId
        manifestPlaceholders["prettyListenerBuildSourceRevision"] = releaseSourceRevision
    }

    signingConfigs {
        if (hasReleaseSigning) {
            create("release") {
                storeFile = file(releaseStorePath!!)
                storePassword = releaseStorePassword
                keyAlias = releaseKeyAlias
                keyPassword = releaseKeyPassword
            }
        }
    }

    buildTypes {
        release {
            signingConfig = when {
                hasReleaseSigning -> signingConfigs.getByName("release")
                allowDebugReleaseSigning -> signingConfigs.getByName("debug")
                else -> null
            }
        }
    }
}

gradle.taskGraph.whenReady {
    val runsReleaseTask = allTasks.any {
        it.path.startsWith(":app:") && it.name.contains("release", ignoreCase = true)
    }
    if (runsReleaseTask && !hasReleaseSigning && !allowDebugReleaseSigning) {
        throw GradleException(
            "Android release builds require PRETTY_LISTENER_ANDROID_KEYSTORE, " +
                "PRETTY_LISTENER_ANDROID_STORE_PASSWORD, " +
                "PRETTY_LISTENER_ANDROID_KEY_ALIAS, and " +
                "PRETTY_LISTENER_ANDROID_KEY_PASSWORD. Set " +
                "PRETTY_LISTENER_ALLOW_DEBUG_RELEASE_SIGNING=true only for a " +
                "non-public local preview.",
        )
    }
    if (runsReleaseTask) {
        if (releaseDemoMode != "false") {
            throw GradleException("Android release builds require --dart-define=DEMO_MODE=false.")
        }
        if (releaseDevUser.isNotBlank()) {
            throw GradleException("Android release builds must not set DEV_USER.")
        }
        if (releaseMobileClientId != "pretty-listener-mobile") {
            throw GradleException(
                "Android releases require OIDC_MOBILE_CLIENT_ID=pretty-listener-mobile.",
            )
        }
        if (!releaseSourceRevision.matches(Regex("(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})"))) {
            throw GradleException(
                "Android releases require a full BUILD_SOURCE_REVISION.",
            )
        }
    }
    if (runsReleaseTask && hasReleaseSigning) {
        val requiredDefines = listOf(
            "API_BASE_URL",
            "OIDC_ISSUER",
            "OIDC_MOBILE_CLIENT_ID",
            "DEMO_MODE",
            "BUILD_SOURCE_REVISION",
        )
        val missing = requiredDefines.filterNot(dartDefines::containsKey)
        if (missing.isNotEmpty()) {
            throw GradleException(
                "Signed Android releases require explicit dart-defines: ${missing.joinToString()}.",
            )
        }
        if (!isPublicProductionEndpoint(releaseApiBaseUrl, "/api")) {
            throw GradleException(
                "Signed Android releases require a canonical public HTTPS API ending in /api.",
            )
        }
        if (!isPublicProductionEndpoint(releaseOidcIssuer, "/realms/pretty-listener")) {
            throw GradleException(
                "Signed Android releases require the production Pretty Listener OIDC issuer.",
            )
        }
    }
}

kotlin {
    compilerOptions {
        jvmTarget = org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17
    }
}

flutter {
    source = "../.."
}
