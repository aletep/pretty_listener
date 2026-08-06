import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:intl/intl.dart';

import '../core/context_extensions.dart';
import '../models/models.dart';
import '../state/app_state.dart';
import '../widgets/common.dart';

class DialogsScreen extends ConsumerStatefulWidget {
  const DialogsScreen({super.key});

  @override
  ConsumerState<DialogsScreen> createState() => _DialogsScreenState();
}

class _DialogsScreenState extends ConsumerState<DialogsScreen> {
  final _searchController = TextEditingController();
  String _query = '';

  @override
  void dispose() {
    _searchController.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final dialogs = ref.watch(dialogsProvider);
    return PageFrame(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          PageHeading(
            title: context.l10n.dialogsTitle,
            subtitle: context.l10n.dialogsSubtitle,
            action: FilledButton.icon(
              onPressed: _createDialog,
              icon: const Icon(Icons.add_rounded),
              label: Text(context.l10n.newDialog),
            ),
          ),
          const SizedBox(height: 24),
          TextField(
            controller: _searchController,
            onChanged: (value) =>
                setState(() => _query = value.trim().toLowerCase()),
            decoration: InputDecoration(
              hintText: context.l10n.searchDialogs,
              prefixIcon: const Icon(Icons.search_rounded),
              suffixIcon: _query.isEmpty
                  ? null
                  : IconButton(
                      tooltip: context.l10n.close,
                      onPressed: () {
                        _searchController.clear();
                        setState(() => _query = '');
                      },
                      icon: const Icon(Icons.close_rounded),
                    ),
            ),
          ),
          const SizedBox(height: 18),
          Expanded(
            child: dialogs.when(
              loading: () => const _DialogListSkeleton(),
              error: (error, stack) => EmptyState(
                icon: Icons.cloud_off_outlined,
                title: context.l10n.errorTitle,
                body: error.toString(),
                action: FilledButton.icon(
                  onPressed: () => ref.invalidate(dialogsProvider),
                  icon: const Icon(Icons.refresh_rounded),
                  label: Text(context.l10n.retry),
                ),
              ),
              data: (items) {
                final filtered = items.where((item) {
                  return _query.isEmpty ||
                      item.title.toLowerCase().contains(_query);
                }).toList();
                if (filtered.isEmpty) {
                  return EmptyState(
                    icon: _query.isEmpty
                        ? Icons.chat_bubble_outline_rounded
                        : Icons.search_off_rounded,
                    title: context.l10n.emptyDialogs,
                    body: context.l10n.emptyDialogsBody,
                    action: _query.isEmpty
                        ? FilledButton.icon(
                            onPressed: _createDialog,
                            icon: const Icon(Icons.add_rounded),
                            label: Text(context.l10n.createFirst),
                          )
                        : null,
                  );
                }
                return RefreshIndicator(
                  onRefresh: () => ref.refresh(dialogsProvider.future),
                  child: ListView.separated(
                    physics: const AlwaysScrollableScrollPhysics(),
                    itemCount: filtered.length,
                    separatorBuilder: (context, index) =>
                        const SizedBox(height: 10),
                    itemBuilder: (context, index) => _DialogRow(
                      dialog: filtered[index],
                      onOpen: () => context.go(
                        '/dialogs/${filtered[index].id}/transcript',
                      ),
                      onRename: () => _renameDialog(filtered[index]),
                      onDelete: () => _deleteDialog(filtered[index]),
                    ),
                  ),
                );
              },
            ),
          ),
        ],
      ),
    );
  }

  Future<void> _createDialog() async {
    final title = await _showTitleDialog();
    if (title == null || title.trim().isEmpty) return;
    try {
      final dialog = await ref.read(repositoryProvider).createDialog(title);
      ref.invalidate(dialogsProvider);
      if (mounted) context.go('/dialogs/${dialog.id}/transcript');
    } catch (error) {
      _showError(error);
    }
  }

  Future<void> _renameDialog(ConversationDialog dialog) async {
    final title = await _showTitleDialog(initialValue: dialog.title);
    if (title == null || title.trim().isEmpty || title.trim() == dialog.title) {
      return;
    }
    try {
      await ref.read(repositoryProvider).renameDialog(dialog, title);
      ref.invalidate(dialogsProvider);
    } catch (error) {
      _showError(error);
    }
  }

  Future<void> _deleteDialog(ConversationDialog dialog) async {
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: Text(context.l10n.deleteDialogTitle),
        content: Text(context.l10n.deleteDialogBody),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context, false),
            child: Text(context.l10n.cancel),
          ),
          FilledButton.icon(
            style: FilledButton.styleFrom(
              backgroundColor: Theme.of(context).colorScheme.error,
              foregroundColor: Theme.of(context).colorScheme.onError,
            ),
            onPressed: () => Navigator.pop(context, true),
            icon: const Icon(Icons.delete_outline_rounded),
            label: Text(context.l10n.delete),
          ),
        ],
      ),
    );
    if (confirmed != true) return;
    try {
      await ref.read(repositoryProvider).deleteDialog(dialog.id);
      ref.invalidate(dialogsProvider);
    } catch (error) {
      _showError(error);
    }
  }

  Future<String?> _showTitleDialog({String? initialValue}) async {
    final controller = TextEditingController(text: initialValue);
    final result = await showDialog<String>(
      context: context,
      builder: (context) => AlertDialog(
        title: Text(
          initialValue == null ? context.l10n.newDialog : context.l10n.rename,
        ),
        content: TextField(
          controller: controller,
          autofocus: true,
          maxLength: 500,
          textInputAction: TextInputAction.done,
          decoration: InputDecoration(labelText: context.l10n.dialogTitle),
          onSubmitted: (value) {
            if (value.trim().isNotEmpty) Navigator.pop(context, value.trim());
          },
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context),
            child: Text(context.l10n.cancel),
          ),
          FilledButton(
            onPressed: () {
              if (controller.text.trim().isNotEmpty) {
                Navigator.pop(context, controller.text.trim());
              }
            },
            child: Text(
              initialValue == null ? context.l10n.create : context.l10n.save,
            ),
          ),
        ],
      ),
    );
    controller.dispose();
    return result;
  }

  void _showError(Object error) {
    if (!mounted) return;
    ScaffoldMessenger.of(
      context,
    ).showSnackBar(SnackBar(content: Text(error.toString())));
  }
}

class _DialogRow extends StatelessWidget {
  const _DialogRow({
    required this.dialog,
    required this.onOpen,
    required this.onRename,
    required this.onDelete,
  });

  final ConversationDialog dialog;
  final VoidCallback onOpen;
  final VoidCallback onRename;
  final VoidCallback onDelete;

  @override
  Widget build(BuildContext context) {
    final locale = Localizations.localeOf(context).toLanguageTag();
    final formatted = DateFormat.yMMMd(
      locale,
    ).add_Hm().format(dialog.startedAt);
    return Card(
      child: InkWell(
        onTap: onOpen,
        borderRadius: BorderRadius.circular(8),
        child: ConstrainedBox(
          constraints: const BoxConstraints(minHeight: 86),
          child: Padding(
            padding: const EdgeInsets.fromLTRB(16, 13, 8, 13),
            child: Row(
              children: [
                Container(
                  width: 44,
                  height: 44,
                  decoration: BoxDecoration(
                    color: Theme.of(context).colorScheme.primaryContainer,
                    borderRadius: BorderRadius.circular(7),
                  ),
                  child: Icon(
                    Icons.graphic_eq_rounded,
                    color: Theme.of(context).colorScheme.onPrimaryContainer,
                  ),
                ),
                const SizedBox(width: 14),
                Expanded(
                  child: Column(
                    mainAxisSize: MainAxisSize.min,
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        dialog.title,
                        maxLines: 2,
                        overflow: TextOverflow.ellipsis,
                        style: Theme.of(context).textTheme.titleMedium,
                      ),
                      const SizedBox(height: 5),
                      Row(
                        children: [
                          Icon(
                            Icons.schedule_rounded,
                            size: 15,
                            color: Theme.of(
                              context,
                            ).colorScheme.onSurfaceVariant,
                          ),
                          const SizedBox(width: 5),
                          Flexible(
                            child: Text(
                              formatted,
                              maxLines: 1,
                              overflow: TextOverflow.ellipsis,
                              style: Theme.of(context).textTheme.bodySmall
                                  ?.copyWith(
                                    color: Theme.of(
                                      context,
                                    ).colorScheme.onSurfaceVariant,
                                  ),
                            ),
                          ),
                          if (dialog.isProcessing) ...[
                            const SizedBox(width: 10),
                            StatusPill(
                              label: context.l10n.processing,
                              icon: Icons.sync_rounded,
                            ),
                          ],
                        ],
                      ),
                    ],
                  ),
                ),
                PopupMenuButton<String>(
                  tooltip: context.l10n.menu,
                  onSelected: (value) =>
                      value == 'rename' ? onRename() : onDelete(),
                  itemBuilder: (context) => [
                    PopupMenuItem(
                      value: 'rename',
                      child: ListTile(
                        contentPadding: EdgeInsets.zero,
                        leading: const Icon(Icons.edit_outlined),
                        title: Text(context.l10n.rename),
                      ),
                    ),
                    PopupMenuItem(
                      value: 'delete',
                      child: ListTile(
                        contentPadding: EdgeInsets.zero,
                        leading: Icon(
                          Icons.delete_outline_rounded,
                          color: Theme.of(context).colorScheme.error,
                        ),
                        title: Text(
                          context.l10n.delete,
                          style: TextStyle(
                            color: Theme.of(context).colorScheme.error,
                          ),
                        ),
                      ),
                    ),
                  ],
                ),
                const Icon(Icons.chevron_right_rounded),
              ],
            ),
          ),
        ),
      ),
    );
  }
}

class _DialogListSkeleton extends StatelessWidget {
  const _DialogListSkeleton();

  @override
  Widget build(BuildContext context) {
    return ListView.separated(
      itemCount: 5,
      separatorBuilder: (context, index) => const SizedBox(height: 10),
      itemBuilder: (context, index) => Container(
        height: 86,
        decoration: BoxDecoration(
          color: Theme.of(context).colorScheme.surfaceContainer,
          borderRadius: BorderRadius.circular(8),
          border: Border.all(
            color: Theme.of(context).colorScheme.outlineVariant,
          ),
        ),
      ),
    );
  }
}
