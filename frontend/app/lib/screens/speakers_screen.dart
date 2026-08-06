import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../core/context_extensions.dart';
import '../models/models.dart';
import '../state/app_state.dart';
import '../widgets/common.dart';

class SpeakersScreen extends ConsumerStatefulWidget {
  const SpeakersScreen({super.key});

  @override
  ConsumerState<SpeakersScreen> createState() => _SpeakersScreenState();
}

class _SpeakersScreenState extends ConsumerState<SpeakersScreen> {
  final Set<String> _selected = {};

  @override
  Widget build(BuildContext context) {
    final speakers = ref.watch(speakersProvider);
    return PageFrame(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          PageHeading(
            title: context.l10n.speakersTitle,
            subtitle: context.l10n.speakersSubtitle,
            action: FilledButton.icon(
              onPressed: _createSpeaker,
              icon: const Icon(Icons.person_add_alt_rounded),
              label: Text(context.l10n.newSpeaker),
            ),
          ),
          const SizedBox(height: 22),
          if (_selected.length >= 2) ...[
            Container(
              padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
              decoration: BoxDecoration(
                color: Theme.of(context).colorScheme.primaryContainer,
                borderRadius: BorderRadius.circular(7),
              ),
              child: Row(
                children: [
                  Expanded(
                    child: Text(
                      '${_selected.length} ${context.l10n.speakers.toLowerCase()}',
                      style: Theme.of(context).textTheme.labelLarge,
                    ),
                  ),
                  TextButton(
                    onPressed: () => setState(_selected.clear),
                    child: Text(context.l10n.cancel),
                  ),
                  const SizedBox(width: 6),
                  FilledButton.icon(
                    onPressed: () =>
                        _mergeSpeakers(speakers.valueOrNull ?? const []),
                    icon: const Icon(Icons.merge_rounded),
                    label: Text(context.l10n.merge),
                  ),
                ],
              ),
            ),
            const SizedBox(height: 14),
          ],
          Expanded(
            child: speakers.when(
              loading: () => const Center(child: CircularProgressIndicator()),
              error: (error, stack) => EmptyState(
                icon: Icons.error_outline_rounded,
                title: context.l10n.errorTitle,
                body: error.toString(),
                action: FilledButton.icon(
                  onPressed: () => ref.invalidate(speakersProvider),
                  icon: const Icon(Icons.refresh_rounded),
                  label: Text(context.l10n.retry),
                ),
              ),
              data: (items) {
                if (items.isEmpty) {
                  return EmptyState(
                    icon: Icons.people_outline_rounded,
                    title: context.l10n.noSpeakers,
                    body: context.l10n.speakersSubtitle,
                    action: FilledButton.icon(
                      onPressed: _createSpeaker,
                      icon: const Icon(Icons.person_add_alt_rounded),
                      label: Text(context.l10n.newSpeaker),
                    ),
                  );
                }
                return RefreshIndicator(
                  onRefresh: () => ref.refresh(speakersProvider.future),
                  child: ListView.separated(
                    physics: const AlwaysScrollableScrollPhysics(),
                    itemCount: items.length,
                    separatorBuilder: (context, index) =>
                        const SizedBox(height: 10),
                    itemBuilder: (context, index) {
                      final speaker = items[index];
                      return Card(
                        child: ListTile(
                          minTileHeight: 76,
                          leading: Checkbox(
                            value: _selected.contains(speaker.id),
                            onChanged: (selected) => setState(() {
                              selected == true
                                  ? _selected.add(speaker.id)
                                  : _selected.remove(speaker.id);
                            }),
                          ),
                          title: Text(speaker.displayName),
                          subtitle: Text(
                            speaker.canonicalSpeakerId == null
                                ? context.l10n.synced
                                : context.l10n.merge,
                          ),
                          trailing: PopupMenuButton<String>(
                            tooltip: context.l10n.menu,
                            onSelected: (value) => value == 'rename'
                                ? _renameSpeaker(speaker)
                                : _deleteSpeaker(speaker),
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
                                      color: Theme.of(
                                        context,
                                      ).colorScheme.error,
                                    ),
                                  ),
                                ),
                              ),
                            ],
                          ),
                        ),
                      );
                    },
                  ),
                );
              },
            ),
          ),
        ],
      ),
    );
  }

  Future<void> _createSpeaker() async {
    final name = await _askName();
    if (name == null || name.isEmpty) return;
    await _run(() => ref.read(repositoryProvider).createSpeaker(name));
  }

  Future<void> _renameSpeaker(Speaker speaker) async {
    final name = await _askName(initialValue: speaker.displayName);
    if (name == null || name.isEmpty || name == speaker.displayName) return;
    await _run(() => ref.read(repositoryProvider).renameSpeaker(speaker, name));
  }

  Future<void> _deleteSpeaker(Speaker speaker) async {
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: Text(context.l10n.delete),
        content: Text(speaker.displayName),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context, false),
            child: Text(context.l10n.cancel),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(context, true),
            child: Text(context.l10n.delete),
          ),
        ],
      ),
    );
    if (confirmed == true) {
      await _run(() => ref.read(repositoryProvider).deleteSpeaker(speaker.id));
    }
  }

  Future<void> _mergeSpeakers(List<Speaker> speakers) async {
    final selected = speakers
        .where((item) => _selected.contains(item.id))
        .toList();
    if (selected.length < 2) return;
    final target = await showDialog<String>(
      context: context,
      builder: (context) => SimpleDialog(
        title: Text(context.l10n.merge),
        children: [
          for (final speaker in selected)
            SimpleDialogOption(
              onPressed: () => Navigator.pop(context, speaker.id),
              child: ListTile(
                leading: const Icon(Icons.person_outline_rounded),
                title: Text(speaker.displayName),
              ),
            ),
        ],
      ),
    );
    if (target == null) return;
    final sources = _selected.where((id) => id != target).toList();
    await _run(
      () => ref.read(repositoryProvider).mergeSpeakers(sources, target),
    );
    setState(_selected.clear);
    ref.invalidate(utterancesProvider);
  }

  Future<String?> _askName({String? initialValue}) async {
    final controller = TextEditingController(text: initialValue);
    final result = await showDialog<String>(
      context: context,
      builder: (context) => AlertDialog(
        title: Text(
          initialValue == null
              ? context.l10n.newSpeaker
              : context.l10n.renameSpeaker,
        ),
        content: TextField(
          controller: controller,
          autofocus: true,
          maxLength: 255,
          decoration: InputDecoration(labelText: context.l10n.speakerName),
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
            child: Text(context.l10n.save),
          ),
        ],
      ),
    );
    controller.dispose();
    return result;
  }

  Future<void> _run(Future<Object?> Function() operation) async {
    try {
      await operation();
      ref.invalidate(speakersProvider);
    } catch (error) {
      if (mounted) {
        ScaffoldMessenger.of(
          context,
        ).showSnackBar(SnackBar(content: Text(error.toString())));
      }
    }
  }
}
