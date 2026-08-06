import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';

import '../core/context_extensions.dart';
import '../state/app_state.dart';
import 'common.dart';

class AdaptiveAppShell extends ConsumerWidget {
  const AdaptiveAppShell({
    required this.location,
    required this.child,
    super.key,
  });

  final String location;
  final Widget child;

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final wide = MediaQuery.sizeOf(context).width >= 900;
    if (wide) {
      return Scaffold(
        body: Row(
          children: [
            _DesktopNavigation(location: location),
            VerticalDivider(
              width: 1,
              color: Theme.of(context).colorScheme.outlineVariant,
            ),
            Expanded(child: child),
          ],
        ),
      );
    }

    return Scaffold(
      appBar: AppBar(
        toolbarHeight: 58,
        titleSpacing: 16,
        title: const BrandLogo(size: 29),
        actions: [
          IconButton(
            tooltip: context.l10n.navSpeakers,
            onPressed: () => context.go('/speakers'),
            icon: const Icon(Icons.people_outline_rounded),
          ),
          const SizedBox(width: 4),
        ],
        bottom: PreferredSize(
          preferredSize: const Size.fromHeight(1),
          child: Divider(color: Theme.of(context).colorScheme.outlineVariant),
        ),
      ),
      body: child,
      bottomNavigationBar: NavigationBar(
        selectedIndex: _mobileIndex(location),
        onDestinationSelected: (index) => context.go(switch (index) {
          0 => '/dialogs',
          1 => '/record',
          2 => '/import',
          _ => '/settings',
        }),
        destinations: [
          NavigationDestination(
            icon: const Icon(Icons.chat_bubble_outline_rounded),
            selectedIcon: const Icon(Icons.chat_bubble_rounded),
            label: context.l10n.navDialogs,
          ),
          NavigationDestination(
            icon: const Icon(Icons.mic_none_rounded),
            selectedIcon: const Icon(Icons.mic_rounded),
            label: context.l10n.navRecord,
          ),
          NavigationDestination(
            icon: const Icon(Icons.upload_file_outlined),
            selectedIcon: const Icon(Icons.upload_file_rounded),
            label: context.l10n.navImport,
          ),
          NavigationDestination(
            icon: const Icon(Icons.settings_outlined),
            selectedIcon: const Icon(Icons.settings_rounded),
            label: context.l10n.navSettings,
          ),
        ],
      ),
    );
  }

  int _mobileIndex(String path) {
    if (path.startsWith('/record')) return 1;
    if (path.startsWith('/import')) return 2;
    if (path.startsWith('/settings') || path.startsWith('/speakers')) return 3;
    return 0;
  }
}

class _DesktopNavigation extends ConsumerWidget {
  const _DesktopNavigation({required this.location});
  final String location;

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final user = ref.watch(authControllerProvider).user;
    final items = [
      _NavItem(
        context.l10n.navDialogs,
        Icons.chat_bubble_outline_rounded,
        '/dialogs',
      ),
      _NavItem(context.l10n.navRecord, Icons.mic_none_rounded, '/record'),
      _NavItem(context.l10n.navImport, Icons.upload_file_outlined, '/import'),
      _NavItem(
        context.l10n.navSpeakers,
        Icons.people_outline_rounded,
        '/speakers',
      ),
    ];
    return Container(
      width: 232,
      color: Theme.of(context).colorScheme.surfaceContainerLow,
      padding: const EdgeInsets.fromLTRB(14, 18, 14, 14),
      child: SafeArea(
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            const Padding(
              padding: EdgeInsets.symmetric(horizontal: 8),
              child: BrandLogo(size: 31),
            ),
            const SizedBox(height: 28),
            for (final item in items)
              _NavigationButton(item: item, location: location),
            const Spacer(),
            _NavigationButton(
              item: _NavItem(
                context.l10n.navSettings,
                Icons.settings_outlined,
                '/settings',
              ),
              location: location,
            ),
            const SizedBox(height: 8),
            Container(
              padding: const EdgeInsets.all(10),
              decoration: BoxDecoration(
                border: Border.all(
                  color: Theme.of(context).colorScheme.outlineVariant,
                ),
                borderRadius: BorderRadius.circular(7),
                color: Theme.of(context).colorScheme.surfaceContainer,
              ),
              child: Row(
                children: [
                  CircleAvatar(
                    radius: 17,
                    backgroundColor: Theme.of(
                      context,
                    ).colorScheme.primaryContainer,
                    child: Text(
                      (user?.name.isNotEmpty == true ? user!.name[0] : 'P')
                          .toUpperCase(),
                      style: TextStyle(
                        color: Theme.of(context).colorScheme.onPrimaryContainer,
                        fontWeight: FontWeight.w700,
                      ),
                    ),
                  ),
                  const SizedBox(width: 10),
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          user?.name ?? 'Pretty Listener',
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                          style: Theme.of(context).textTheme.labelLarge,
                        ),
                        Text(
                          user?.isDemo == true
                              ? context.l10n.demoMode
                              : context.l10n.synced,
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                          style: Theme.of(context).textTheme.bodySmall
                              ?.copyWith(
                                color: Theme.of(
                                  context,
                                ).colorScheme.onSurfaceVariant,
                              ),
                        ),
                      ],
                    ),
                  ),
                ],
              ),
            ),
          ],
        ),
      ),
    );
  }
}

class _NavItem {
  const _NavItem(this.label, this.icon, this.path);
  final String label;
  final IconData icon;
  final String path;
}

class _NavigationButton extends StatelessWidget {
  const _NavigationButton({required this.item, required this.location});
  final _NavItem item;
  final String location;

  @override
  Widget build(BuildContext context) {
    final selected = location.startsWith(item.path);
    return Padding(
      padding: const EdgeInsets.only(bottom: 4),
      child: Material(
        color: selected
            ? Theme.of(context).colorScheme.primaryContainer
            : Colors.transparent,
        borderRadius: BorderRadius.circular(6),
        child: InkWell(
          onTap: () => context.go(item.path),
          borderRadius: BorderRadius.circular(6),
          child: SizedBox(
            height: 44,
            child: Padding(
              padding: const EdgeInsets.symmetric(horizontal: 12),
              child: Row(
                children: [
                  Icon(
                    item.icon,
                    size: 20,
                    color: selected
                        ? Theme.of(context).colorScheme.primary
                        : null,
                  ),
                  const SizedBox(width: 12),
                  Expanded(
                    child: Text(
                      item.label,
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: Theme.of(context).textTheme.labelLarge?.copyWith(
                        color: selected
                            ? Theme.of(context).colorScheme.primary
                            : null,
                      ),
                    ),
                  ),
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }
}
