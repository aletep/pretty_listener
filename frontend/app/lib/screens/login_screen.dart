import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:url_launcher/url_launcher.dart';

import '../auth/auth_controller.dart';
import '../core/app_theme.dart';
import '../core/context_extensions.dart';
import '../state/app_state.dart';
import '../widgets/common.dart';

class LoginScreen extends ConsumerStatefulWidget {
  const LoginScreen({super.key});

  @override
  ConsumerState<LoginScreen> createState() => _LoginScreenState();
}

class _LoginScreenState extends ConsumerState<LoginScreen> {
  @override
  void initState() {
    super.initState();
    final requested = Uri.base.queryParameters['locale'];
    if (requested != null &&
        LocaleController.supportedCodes.contains(requested)) {
      scheduleMicrotask(
        () => ref.read(localeProvider).setLocale(Locale(requested)),
      );
    }
  }

  @override
  Widget build(BuildContext context) {
    final auth = ref.watch(authControllerProvider);
    final config = ref.watch(appConfigProvider);
    final wide = MediaQuery.sizeOf(context).width >= 860;
    return Scaffold(
      body: SafeArea(
        child: Row(
          children: [
            if (wide) const Expanded(flex: 5, child: _LoginVisual()),
            Expanded(
              flex: 4,
              child: Center(
                child: SingleChildScrollView(
                  padding: const EdgeInsets.symmetric(
                    horizontal: 28,
                    vertical: 32,
                  ),
                  child: ConstrainedBox(
                    constraints: const BoxConstraints(maxWidth: 430),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.stretch,
                      children: [
                        if (!wide) ...[
                          const BrandLogo(size: 38),
                          const SizedBox(height: 38),
                        ],
                        Text(
                          context.l10n.loginTitle,
                          style: Theme.of(context).textTheme.headlineLarge,
                        ),
                        const SizedBox(height: 12),
                        Text(
                          context.l10n.loginSubtitle,
                          style: Theme.of(context).textTheme.bodyLarge
                              ?.copyWith(
                                color: Theme.of(
                                  context,
                                ).colorScheme.onSurfaceVariant,
                              ),
                        ),
                        const SizedBox(height: 32),
                        if (config.googleIdentityProviderEnabled) ...[
                          _ProviderButton(
                            label: context.l10n.continueGoogle,
                            mark: 'G',
                            markColor: const Color(0xFF4285F4),
                            busy: auth.status == AuthStatus.signingIn,
                            onPressed: () => auth.signIn('google'),
                          ),
                          const SizedBox(height: 12),
                        ],
                        if (config.yandexIdentityProviderEnabled) ...[
                          _ProviderButton(
                            label: context.l10n.continueYandex,
                            mark: 'Y',
                            markColor: const Color(0xFFFC3F1D),
                            busy: auth.status == AuthStatus.signingIn,
                            onPressed: () => auth.signIn('yandex'),
                          ),
                          const SizedBox(height: 12),
                        ],
                        OutlinedButton.icon(
                          onPressed: auth.status == AuthStatus.signingIn
                              ? null
                              : () => auth.signIn('oidc'),
                          style: OutlinedButton.styleFrom(
                            minimumSize: const Size.fromHeight(52),
                            foregroundColor: Theme.of(
                              context,
                            ).colorScheme.onSurface,
                            backgroundColor: Theme.of(
                              context,
                            ).colorScheme.surfaceContainer,
                          ),
                          icon: const Icon(
                            Icons.lock_outline_rounded,
                            size: 21,
                          ),
                          label: Text(context.l10n.continuePrettyListener),
                        ),
                        if (auth.status == AuthStatus.signingIn) ...[
                          const SizedBox(height: 18),
                          Row(
                            children: [
                              const SizedBox.square(
                                dimension: 16,
                                child: CircularProgressIndicator(
                                  strokeWidth: 2,
                                ),
                              ),
                              const SizedBox(width: 10),
                              Expanded(child: Text(context.l10n.authProgress)),
                            ],
                          ),
                        ],
                        if (auth.error != null) ...[
                          const SizedBox(height: 18),
                          _AuthError(message: auth.error!),
                        ],
                        const SizedBox(height: 22),
                        Row(
                          children: [
                            Icon(
                              Icons.check_circle_outline_rounded,
                              size: 18,
                              color: Theme.of(context).colorScheme.tertiary,
                            ),
                            const SizedBox(width: 8),
                            Expanded(
                              child: Text(
                                context.l10n.freeForever,
                                style: Theme.of(context).textTheme.bodyMedium,
                              ),
                            ),
                          ],
                        ),
                        if (auth.isDemo) ...[
                          const SizedBox(height: 22),
                          Container(
                            padding: const EdgeInsets.all(14),
                            decoration: BoxDecoration(
                              color: Theme.of(
                                context,
                              ).colorScheme.primaryContainer,
                              borderRadius: BorderRadius.circular(7),
                            ),
                            child: Row(
                              crossAxisAlignment: CrossAxisAlignment.start,
                              children: [
                                Icon(
                                  Icons.visibility_outlined,
                                  size: 19,
                                  color: Theme.of(
                                    context,
                                  ).colorScheme.onPrimaryContainer,
                                ),
                                const SizedBox(width: 10),
                                Expanded(
                                  child: Text(
                                    context.l10n.demoNotice,
                                    style: TextStyle(
                                      color: Theme.of(
                                        context,
                                      ).colorScheme.onPrimaryContainer,
                                    ),
                                  ),
                                ),
                              ],
                            ),
                          ),
                        ],
                        const SizedBox(height: 28),
                        Wrap(
                          alignment: WrapAlignment.center,
                          spacing: 18,
                          children: [
                            TextButton(
                              onPressed: () => _openPolicy('privacy'),
                              child: Text(context.l10n.privacy),
                            ),
                            TextButton(
                              onPressed: () => _openPolicy('terms'),
                              child: Text(context.l10n.terms),
                            ),
                          ],
                        ),
                      ],
                    ),
                  ),
                ),
              ),
            ),
          ],
        ),
      ),
    );
  }

  Future<void> _openPolicy(String page) async {
    final language = ref.read(localeProvider).effectiveCode;
    await launchUrl(Uri.base.resolve('/$language/$page/'));
  }
}

class _ProviderButton extends StatelessWidget {
  const _ProviderButton({
    required this.label,
    required this.mark,
    required this.markColor,
    required this.busy,
    required this.onPressed,
  });

  final String label;
  final String mark;
  final Color markColor;
  final bool busy;
  final VoidCallback onPressed;

  @override
  Widget build(BuildContext context) {
    return OutlinedButton(
      onPressed: busy ? null : onPressed,
      style: OutlinedButton.styleFrom(
        minimumSize: const Size.fromHeight(52),
        foregroundColor: Theme.of(context).colorScheme.onSurface,
        backgroundColor: Theme.of(context).colorScheme.surfaceContainer,
      ),
      child: Stack(
        alignment: Alignment.center,
        children: [
          Align(
            alignment: Alignment.centerLeft,
            child: SizedBox.square(
              dimension: 26,
              child: Center(
                child: Text(
                  mark,
                  style: TextStyle(
                    color: markColor,
                    fontSize: 20,
                    fontWeight: FontWeight.w800,
                  ),
                ),
              ),
            ),
          ),
          Padding(
            padding: const EdgeInsets.symmetric(horizontal: 34),
            child: Text(label, textAlign: TextAlign.center),
          ),
        ],
      ),
    );
  }
}

class _AuthError extends StatelessWidget {
  const _AuthError({required this.message});
  final String message;

  @override
  Widget build(BuildContext context) {
    return Container(
      padding: const EdgeInsets.all(12),
      decoration: BoxDecoration(
        color: Theme.of(context).colorScheme.errorContainer,
        borderRadius: BorderRadius.circular(6),
      ),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Icon(
            Icons.error_outline_rounded,
            size: 19,
            color: Theme.of(context).colorScheme.onErrorContainer,
          ),
          const SizedBox(width: 9),
          Expanded(
            child: Text(
              message,
              style: TextStyle(
                color: Theme.of(context).colorScheme.onErrorContainer,
              ),
            ),
          ),
        ],
      ),
    );
  }
}

class _LoginVisual extends StatelessWidget {
  const _LoginVisual();

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    return Container(
      color: scheme.surfaceContainerLow,
      padding: const EdgeInsets.all(48),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          const BrandLogo(size: 38),
          const Spacer(),
          ConstrainedBox(
            constraints: const BoxConstraints(maxWidth: 570),
            child: _TranscriptPreview(scheme: scheme),
          ),
          const Spacer(),
          Row(
            children: [
              _Signal(color: AppColors.blue),
              const SizedBox(width: 6),
              _Signal(color: AppColors.coral),
              const SizedBox(width: 6),
              _Signal(color: scheme.tertiary),
            ],
          ),
        ],
      ),
    );
  }
}

class _TranscriptPreview extends StatelessWidget {
  const _TranscriptPreview({required this.scheme});
  final ColorScheme scheme;

  @override
  Widget build(BuildContext context) {
    return Container(
      decoration: BoxDecoration(
        color: scheme.surfaceContainer,
        borderRadius: BorderRadius.circular(8),
        border: Border.all(color: scheme.outlineVariant),
        boxShadow: [
          BoxShadow(
            color: Colors.black.withValues(alpha: 0.08),
            blurRadius: 28,
            offset: const Offset(0, 14),
          ),
        ],
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Padding(
            padding: const EdgeInsets.all(16),
            child: Row(
              children: [
                Expanded(
                  child: Text(
                    'Product sync',
                    style: Theme.of(context).textTheme.titleMedium,
                  ),
                ),
                StatusPill(
                  label: context.l10n.live,
                  icon: Icons.graphic_eq_rounded,
                  color: AppColors.coral,
                ),
              ],
            ),
          ),
          Divider(color: scheme.outlineVariant),
          const _PreviewLine(
            initials: 'A',
            name: 'Alex',
            time: '10:32',
            text:
                'The import flow is ready. Let us keep the processing state visible.',
            color: AppColors.blue,
          ),
          const _PreviewLine(
            initials: 'S',
            name: 'Sam',
            time: '10:34',
            text: 'Agreed. I will connect it to the backend job status today.',
            color: AppColors.coral,
          ),
          Padding(
            padding: const EdgeInsets.fromLTRB(16, 8, 16, 16),
            child: Row(
              children: List.generate(
                22,
                (index) => Expanded(
                  child: AnimatedContainer(
                    duration: const Duration(milliseconds: 300),
                    height: 5.0 + ((index * 7) % 18),
                    margin: const EdgeInsets.symmetric(horizontal: 1.5),
                    decoration: BoxDecoration(
                      color: index < 15
                          ? scheme.primary
                          : scheme.outlineVariant,
                      borderRadius: BorderRadius.circular(2),
                    ),
                  ),
                ),
              ),
            ),
          ),
        ],
      ),
    );
  }
}

class _PreviewLine extends StatelessWidget {
  const _PreviewLine({
    required this.initials,
    required this.name,
    required this.time,
    required this.text,
    required this.color,
  });
  final String initials;
  final String name;
  final String time;
  final String text;
  final Color color;

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.fromLTRB(16, 14, 16, 10),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          CircleAvatar(
            radius: 17,
            backgroundColor: color.withValues(alpha: 0.13),
            child: Text(
              initials,
              style: TextStyle(color: color, fontWeight: FontWeight.w700),
            ),
          ),
          const SizedBox(width: 11),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  children: [
                    Text(name, style: Theme.of(context).textTheme.labelLarge),
                    const Spacer(),
                    Text(time, style: Theme.of(context).textTheme.bodySmall),
                  ],
                ),
                const SizedBox(height: 5),
                Text(text, style: Theme.of(context).textTheme.bodyMedium),
              ],
            ),
          ),
        ],
      ),
    );
  }
}

class _Signal extends StatelessWidget {
  const _Signal({required this.color});
  final Color color;

  @override
  Widget build(BuildContext context) {
    return Container(
      width: 28,
      height: 4,
      decoration: BoxDecoration(
        color: color,
        borderRadius: BorderRadius.circular(2),
      ),
    );
  }
}
