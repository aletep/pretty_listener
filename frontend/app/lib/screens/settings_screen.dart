import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:package_info_plus/package_info_plus.dart';
import 'package:url_launcher/url_launcher.dart';

import '../core/context_extensions.dart';
import '../state/app_state.dart';
import '../widgets/common.dart';

class SettingsScreen extends ConsumerWidget {
  const SettingsScreen({super.key});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final themeController = ref.watch(themeModeProvider);
    final localeController = ref.watch(localeProvider);
    final auth = ref.watch(authControllerProvider);
    final consent = ref.watch(voiceprintConsentProvider);
    final config = ref.watch(appConfigProvider);

    return PageFrame(
      maxWidth: 920,
      child: ListView(
        children: [
          PageHeading(title: context.l10n.settingsTitle),
          const SizedBox(height: 24),
          _SectionTitle(context.l10n.appearance),
          const SizedBox(height: 9),
          Card(
            child: Padding(
              padding: const EdgeInsets.all(18),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  Text(
                    context.l10n.theme,
                    style: Theme.of(context).textTheme.titleMedium,
                  ),
                  const SizedBox(height: 12),
                  SegmentedButton<ThemeMode>(
                    segments: [
                      ButtonSegment(
                        value: ThemeMode.system,
                        icon: const Icon(Icons.brightness_auto_outlined),
                        label: Text(context.l10n.themeSystem),
                      ),
                      ButtonSegment(
                        value: ThemeMode.light,
                        icon: const Icon(Icons.light_mode_outlined),
                        label: Text(context.l10n.themeLight),
                      ),
                      ButtonSegment(
                        value: ThemeMode.dark,
                        icon: const Icon(Icons.dark_mode_outlined),
                        label: Text(context.l10n.themeDark),
                      ),
                    ],
                    selected: {themeController.mode},
                    onSelectionChanged: (selection) =>
                        ref.read(themeModeProvider).setMode(selection.first),
                    showSelectedIcon: false,
                  ),
                  const SizedBox(height: 20),
                  Text(
                    context.l10n.language,
                    style: Theme.of(context).textTheme.titleMedium,
                  ),
                  const SizedBox(height: 10),
                  DropdownButtonFormField<String>(
                    initialValue:
                        localeController.locale?.languageCode ?? 'system',
                    decoration: InputDecoration(
                      prefixIcon: const Icon(Icons.language_rounded),
                      labelText: context.l10n.selectLanguage,
                    ),
                    items: [
                      DropdownMenuItem(
                        value: 'system',
                        child: Text(context.l10n.themeSystem),
                      ),
                      const DropdownMenuItem(
                        value: 'en',
                        child: Text('English'),
                      ),
                      const DropdownMenuItem(
                        value: 'ru',
                        child: Text('Русский'),
                      ),
                      const DropdownMenuItem(
                        value: 'de',
                        child: Text('Deutsch'),
                      ),
                      const DropdownMenuItem(
                        value: 'fr',
                        child: Text('Français'),
                      ),
                      const DropdownMenuItem(
                        value: 'it',
                        child: Text('Italiano'),
                      ),
                      const DropdownMenuItem(
                        value: 'es',
                        child: Text('Español'),
                      ),
                      const DropdownMenuItem(
                        value: 'pt',
                        child: Text('Português'),
                      ),
                    ],
                    onChanged: (value) => ref
                        .read(localeProvider)
                        .setLocale(
                          value == null || value == 'system'
                              ? null
                              : Locale(value),
                        ),
                  ),
                ],
              ),
            ),
          ),
          const SizedBox(height: 22),
          _SectionTitle(context.l10n.account),
          const SizedBox(height: 9),
          Card(
            child: Padding(
              padding: const EdgeInsets.all(18),
              child: Column(
                children: [
                  Row(
                    children: [
                      CircleAvatar(
                        radius: 24,
                        backgroundColor: Theme.of(
                          context,
                        ).colorScheme.primaryContainer,
                        child: Text(
                          (auth.user?.name.isNotEmpty == true
                                  ? auth.user!.name[0]
                                  : 'P')
                              .toUpperCase(),
                          style: Theme.of(context).textTheme.titleMedium,
                        ),
                      ),
                      const SizedBox(width: 14),
                      Expanded(
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Text(
                              auth.user?.name ?? 'Pretty Listener',
                              style: Theme.of(context).textTheme.titleMedium,
                            ),
                            const SizedBox(height: 3),
                            Text(
                              auth.user?.email ?? '',
                              maxLines: 1,
                              overflow: TextOverflow.ellipsis,
                              style: Theme.of(context).textTheme.bodyMedium
                                  ?.copyWith(
                                    color: Theme.of(
                                      context,
                                    ).colorScheme.onSurfaceVariant,
                                  ),
                            ),
                          ],
                        ),
                      ),
                      OutlinedButton.icon(
                        onPressed: auth.signOut,
                        icon: const Icon(Icons.logout_rounded),
                        label: Text(context.l10n.logOut),
                      ),
                    ],
                  ),
                  const SizedBox(height: 16),
                  const Divider(),
                  ListTile(
                    contentPadding: EdgeInsets.zero,
                    leading: Icon(
                      config.demoMode
                          ? Icons.visibility_outlined
                          : Icons.cloud_done_outlined,
                    ),
                    title: Text(context.l10n.backendStatus),
                    subtitle: Text(
                      config.demoMode
                          ? context.l10n.demoMode
                          : context.l10n.cloudConnected,
                    ),
                  ),
                ],
              ),
            ),
          ),
          const SizedBox(height: 22),
          _SectionTitle(context.l10n.privacyTitle),
          const SizedBox(height: 9),
          Card(
            child: Column(
              children: [
                SwitchListTile(
                  secondary: const Icon(Icons.record_voice_over_outlined),
                  title: Text(context.l10n.voiceprints),
                  subtitle: Text(context.l10n.voiceprintsBody),
                  value: consent.valueOrNull ?? false,
                  onChanged: consent.isLoading
                      ? null
                      : (enabled) async {
                          try {
                            await ref
                                .read(repositoryProvider)
                                .setVoiceprintConsent(enabled);
                            ref.invalidate(voiceprintConsentProvider);
                          } catch (error) {
                            if (context.mounted) {
                              ScaffoldMessenger.of(context).showSnackBar(
                                SnackBar(content: Text(error.toString())),
                              );
                            }
                          }
                        },
                ),
                const Divider(),
                ListTile(
                  leading: const Icon(Icons.security_outlined),
                  title: Text(context.l10n.deviceStorage),
                  trailing: const Icon(Icons.chevron_right_rounded),
                  onTap: () => _openPolicy(ref, 'voiceprints'),
                ),
              ],
            ),
          ),
          const SizedBox(height: 22),
          _SectionTitle(context.l10n.about),
          const SizedBox(height: 9),
          Card(
            child: FutureBuilder<PackageInfo>(
              future: PackageInfo.fromPlatform(),
              builder: (context, snapshot) => ListTile(
                leading: Image.asset(
                  'assets/images/logo.png',
                  width: 38,
                  height: 38,
                ),
                title: const Text('Pretty Listener'),
                subtitle: Text(
                  '${context.l10n.version} ${snapshot.data?.version ?? '1.0.0'}',
                ),
              ),
            ),
          ),
          const SizedBox(height: 28),
        ],
      ),
    );
  }

  Future<void> _openPolicy(WidgetRef ref, String page) async {
    final language = ref.read(localeProvider).effectiveCode;
    await launchUrl(Uri.base.resolve('/$language/$page/'));
  }
}

class _SectionTitle extends StatelessWidget {
  const _SectionTitle(this.title);
  final String title;

  @override
  Widget build(BuildContext context) {
    return Text(
      title,
      style: Theme.of(context).textTheme.labelLarge?.copyWith(
        color: Theme.of(context).colorScheme.onSurfaceVariant,
      ),
    );
  }
}
