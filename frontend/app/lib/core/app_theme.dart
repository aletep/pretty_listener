import 'package:flutter/material.dart';

abstract final class AppColors {
  static const blue = Color(0xFF2563EB);
  static const blueDark = Color(0xFF1D4ED8);
  static const coral = Color(0xFFF36F5B);
  static const green = Color(0xFF16865B);
  static const amber = Color(0xFFC47A0A);
  static const ink = Color(0xFF18191C);
  static const paper = Color(0xFFF7F7F5);
  static const dark = Color(0xFF151619);
  static const darkSurface = Color(0xFF202226);
}

abstract final class AppTheme {
  static ThemeData light() => _theme(Brightness.light);
  static ThemeData dark() => _theme(Brightness.dark);

  static ThemeData _theme(Brightness brightness) {
    final dark = brightness == Brightness.dark;
    final scheme = ColorScheme(
      brightness: brightness,
      primary: dark ? const Color(0xFF8EB1FF) : AppColors.blue,
      onPrimary: dark ? const Color(0xFF0B2558) : Colors.white,
      primaryContainer: dark
          ? const Color(0xFF233B6B)
          : const Color(0xFFE6EEFF),
      onPrimaryContainer: dark
          ? const Color(0xFFD8E4FF)
          : const Color(0xFF123675),
      secondary: dark ? const Color(0xFFFFA493) : AppColors.coral,
      onSecondary: dark ? const Color(0xFF5C160B) : Colors.white,
      secondaryContainer: dark
          ? const Color(0xFF603027)
          : const Color(0xFFFFE8E3),
      onSecondaryContainer: dark
          ? const Color(0xFFFFDAD2)
          : const Color(0xFF742416),
      tertiary: dark ? const Color(0xFF68D7A5) : AppColors.green,
      onTertiary: dark ? const Color(0xFF003824) : Colors.white,
      error: dark ? const Color(0xFFFFB4AB) : const Color(0xFFBA1A1A),
      onError: dark ? const Color(0xFF690005) : Colors.white,
      surface: dark ? AppColors.dark : AppColors.paper,
      onSurface: dark ? const Color(0xFFE8E8E6) : AppColors.ink,
      surfaceContainerLowest: dark ? const Color(0xFF101114) : Colors.white,
      surfaceContainerLow: dark
          ? const Color(0xFF1B1D20)
          : const Color(0xFFF1F1EE),
      surfaceContainer: dark ? AppColors.darkSurface : Colors.white,
      surfaceContainerHigh: dark
          ? const Color(0xFF2A2C30)
          : const Color(0xFFE9E9E6),
      outline: dark ? const Color(0xFF5E6066) : const Color(0xFFC9CAC7),
      outlineVariant: dark ? const Color(0xFF3B3D42) : const Color(0xFFE0E1DE),
      shadow: Colors.black,
      scrim: Colors.black,
      inverseSurface: dark ? const Color(0xFFE8E8E6) : const Color(0xFF303136),
      onInverseSurface: dark
          ? const Color(0xFF303136)
          : const Color(0xFFF4F4F2),
      inversePrimary: dark ? AppColors.blue : const Color(0xFFADC6FF),
    );

    final textTheme = Typography.material2021(platform: TargetPlatform.android)
        .black
        .apply(
          bodyColor: scheme.onSurface,
          displayColor: scheme.onSurface,
          fontFamily: 'sans-serif',
        );

    return ThemeData(
      useMaterial3: true,
      brightness: brightness,
      colorScheme: scheme,
      scaffoldBackgroundColor: scheme.surface,
      textTheme: textTheme.copyWith(
        headlineLarge: textTheme.headlineLarge?.copyWith(
          fontSize: 32,
          fontWeight: FontWeight.w700,
          letterSpacing: 0,
          height: 1.15,
        ),
        headlineMedium: textTheme.headlineMedium?.copyWith(
          fontSize: 25,
          fontWeight: FontWeight.w700,
          letterSpacing: 0,
        ),
        titleLarge: textTheme.titleLarge?.copyWith(
          fontSize: 20,
          fontWeight: FontWeight.w700,
          letterSpacing: 0,
        ),
        titleMedium: textTheme.titleMedium?.copyWith(
          fontWeight: FontWeight.w600,
          letterSpacing: 0,
        ),
        bodyLarge: textTheme.bodyLarge?.copyWith(
          letterSpacing: 0,
          height: 1.45,
        ),
        bodyMedium: textTheme.bodyMedium?.copyWith(
          letterSpacing: 0,
          height: 1.45,
        ),
        labelLarge: textTheme.labelLarge?.copyWith(
          fontWeight: FontWeight.w600,
          letterSpacing: 0,
        ),
      ),
      cardTheme: CardThemeData(
        elevation: 0,
        color: scheme.surfaceContainer,
        margin: EdgeInsets.zero,
        shape: RoundedRectangleBorder(
          borderRadius: BorderRadius.circular(8),
          side: BorderSide(color: scheme.outlineVariant),
        ),
      ),
      inputDecorationTheme: InputDecorationTheme(
        filled: true,
        fillColor: scheme.surfaceContainer,
        contentPadding: const EdgeInsets.symmetric(
          horizontal: 14,
          vertical: 13,
        ),
        border: OutlineInputBorder(
          borderRadius: BorderRadius.circular(6),
          borderSide: BorderSide(color: scheme.outlineVariant),
        ),
        enabledBorder: OutlineInputBorder(
          borderRadius: BorderRadius.circular(6),
          borderSide: BorderSide(color: scheme.outlineVariant),
        ),
        focusedBorder: OutlineInputBorder(
          borderRadius: BorderRadius.circular(6),
          borderSide: BorderSide(color: scheme.primary, width: 2),
        ),
      ),
      filledButtonTheme: FilledButtonThemeData(
        style: FilledButton.styleFrom(
          minimumSize: const Size(44, 44),
          shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(6)),
          padding: const EdgeInsets.symmetric(horizontal: 18, vertical: 12),
        ),
      ),
      outlinedButtonTheme: OutlinedButtonThemeData(
        style: OutlinedButton.styleFrom(
          minimumSize: const Size(44, 44),
          shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(6)),
          padding: const EdgeInsets.symmetric(horizontal: 18, vertical: 12),
          side: BorderSide(color: scheme.outline),
        ),
      ),
      iconButtonTheme: IconButtonThemeData(
        style: IconButton.styleFrom(
          minimumSize: const Size.square(44),
          shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(6)),
        ),
      ),
      dividerTheme: DividerThemeData(color: scheme.outlineVariant, space: 1),
      navigationBarTheme: NavigationBarThemeData(
        elevation: 0,
        height: 68,
        backgroundColor: scheme.surfaceContainer,
        indicatorColor: scheme.primaryContainer,
        labelBehavior: NavigationDestinationLabelBehavior.alwaysShow,
      ),
      snackBarTheme: SnackBarThemeData(
        behavior: SnackBarBehavior.floating,
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(6)),
      ),
      tooltipTheme: TooltipThemeData(
        waitDuration: const Duration(milliseconds: 500),
        decoration: BoxDecoration(
          color: scheme.inverseSurface,
          borderRadius: BorderRadius.circular(4),
        ),
        textStyle: TextStyle(color: scheme.onInverseSurface),
      ),
    );
  }
}
