import 'dart:convert';
import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:intl/intl.dart';
import 'package:share_plus/share_plus.dart';

import '../core/app_theme.dart';
import '../core/context_extensions.dart';
import '../models/models.dart';
import '../state/app_state.dart';
import '../widgets/common.dart';

enum _ExportFormat { text, markdown }

class DialogDetailScreen extends ConsumerStatefulWidget {
  const DialogDetailScreen({
    required this.dialogId,
    required this.tab,
    super.key,
  });

  final String dialogId;
  final String tab;

  @override
  ConsumerState<DialogDetailScreen> createState() => _DialogDetailScreenState();
}

class _DialogDetailScreenState extends ConsumerState<DialogDetailScreen> {
  final _searchController = TextEditingController();
  String _query = '';
  _ExportFormat _format = _ExportFormat.markdown;
  bool _timestamps = true;
  bool _speakerNames = true;

  @override
  void dispose() {
    _searchController.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final dialog = ref.watch(dialogProvider(widget.dialogId));
    return PageFrame(
      maxWidth: 1240,
      child: dialog.when(
        loading: () => const Center(child: CircularProgressIndicator()),
        error: (error, stack) => EmptyState(
          icon: Icons.error_outline_rounded,
          title: context.l10n.errorTitle,
          body: error.toString(),
          action: FilledButton.icon(
            onPressed: () => ref.invalidate(dialogProvider(widget.dialogId)),
            icon: const Icon(Icons.refresh_rounded),
            label: Text(context.l10n.retry),
          ),
        ),
        data: (item) => Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            _DialogHeader(
              dialog: item,
              onBack: () => context.go('/dialogs'),
              onRecord: () => context.go('/record?dialog=${item.id}'),
            ),
            const SizedBox(height: 20),
            _DialogTabs(
              selected: widget.tab,
              onSelected: (tab) => context.go('/dialogs/${item.id}/$tab'),
            ),
            const SizedBox(height: 18),
            Expanded(child: _buildTab(item)),
          ],
        ),
      ),
    );
  }

  Widget _buildTab(ConversationDialog dialog) {
    return switch (widget.tab) {
      'speakers' => _DialogSpeakersTab(dialogId: dialog.id),
      'summary' => _SummaryTab(dialogId: dialog.id),
      'export' => _ExportTab(
        dialog: dialog,
        format: _format,
        timestamps: _timestamps,
        speakerNames: _speakerNames,
        onFormatChanged: (value) => setState(() => _format = value),
        onTimestampsChanged: (value) => setState(() => _timestamps = value),
        onSpeakerNamesChanged: (value) => setState(() => _speakerNames = value),
      ),
      _ => _TranscriptTab(
        dialogId: dialog.id,
        query: _query,
        searchController: _searchController,
        onSearchChanged: (value) =>
            setState(() => _query = value.trim().toLowerCase()),
      ),
    };
  }
}

class _DialogHeader extends StatelessWidget {
  const _DialogHeader({
    required this.dialog,
    required this.onBack,
    required this.onRecord,
  });
  final ConversationDialog dialog;
  final VoidCallback onBack;
  final VoidCallback onRecord;

  @override
  Widget build(BuildContext context) {
    final locale = Localizations.localeOf(context).toLanguageTag();
    final date = DateFormat.yMMMMd(locale).add_Hm().format(dialog.startedAt);
    final compact = MediaQuery.sizeOf(context).width < 650;
    final copy = Row(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        IconButton(
          tooltip: context.l10n.back,
          onPressed: onBack,
          icon: const Icon(Icons.arrow_back_rounded),
        ),
        const SizedBox(width: 8),
        Expanded(
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(
                dialog.title,
                maxLines: 2,
                overflow: TextOverflow.ellipsis,
                style: Theme.of(context).textTheme.headlineMedium,
              ),
              const SizedBox(height: 6),
              Wrap(
                spacing: 10,
                runSpacing: 7,
                crossAxisAlignment: WrapCrossAlignment.center,
                children: [
                  Text(
                    date,
                    style: Theme.of(context).textTheme.bodyMedium?.copyWith(
                      color: Theme.of(context).colorScheme.onSurfaceVariant,
                    ),
                  ),
                  StatusPill(
                    label: dialog.isProcessing
                        ? context.l10n.processing
                        : context.l10n.synced,
                    icon: dialog.isProcessing
                        ? Icons.sync_rounded
                        : Icons.cloud_done_outlined,
                  ),
                ],
              ),
            ],
          ),
        ),
      ],
    );
    final action = FilledButton.icon(
      onPressed: onRecord,
      icon: const Icon(Icons.mic_rounded),
      label: Text(context.l10n.startRecording),
    );
    if (compact) {
      return Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [copy, const SizedBox(height: 16), action],
      );
    }
    return Row(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Expanded(child: copy),
        const SizedBox(width: 20),
        action,
      ],
    );
  }
}

class _DialogTabs extends StatelessWidget {
  const _DialogTabs({required this.selected, required this.onSelected});
  final String selected;
  final ValueChanged<String> onSelected;

  @override
  Widget build(BuildContext context) {
    final tabs = [
      ('transcript', context.l10n.transcript, Icons.notes_rounded),
      ('speakers', context.l10n.speakers, Icons.people_outline_rounded),
      ('summary', context.l10n.summary, Icons.auto_awesome_outlined),
      ('export', context.l10n.export, Icons.ios_share_outlined),
    ];
    return SizedBox(
      height: 44,
      child: ListView.separated(
        scrollDirection: Axis.horizontal,
        itemCount: tabs.length,
        separatorBuilder: (context, index) => const SizedBox(width: 6),
        itemBuilder: (context, index) {
          final tab = tabs[index];
          final active = selected == tab.$1 || (selected.isEmpty && index == 0);
          return Material(
            color: active
                ? Theme.of(context).colorScheme.primaryContainer
                : Theme.of(context).colorScheme.surfaceContainer,
            borderRadius: BorderRadius.circular(6),
            child: InkWell(
              onTap: () => onSelected(tab.$1),
              borderRadius: BorderRadius.circular(6),
              child: Container(
                padding: const EdgeInsets.symmetric(horizontal: 14),
                decoration: BoxDecoration(
                  borderRadius: BorderRadius.circular(6),
                  border: Border.all(
                    color: active
                        ? Theme.of(
                            context,
                          ).colorScheme.primary.withValues(alpha: 0.3)
                        : Theme.of(context).colorScheme.outlineVariant,
                  ),
                ),
                child: Row(
                  children: [
                    Icon(
                      tab.$3,
                      size: 18,
                      color: active
                          ? Theme.of(context).colorScheme.primary
                          : null,
                    ),
                    const SizedBox(width: 8),
                    Text(
                      tab.$2,
                      style: Theme.of(context).textTheme.labelLarge?.copyWith(
                        color: active
                            ? Theme.of(context).colorScheme.primary
                            : null,
                      ),
                    ),
                  ],
                ),
              ),
            ),
          );
        },
      ),
    );
  }
}

class _TranscriptTab extends ConsumerStatefulWidget {
  const _TranscriptTab({
    required this.dialogId,
    required this.query,
    required this.searchController,
    required this.onSearchChanged,
  });
  final String dialogId;
  final String query;
  final TextEditingController searchController;
  final ValueChanged<String> onSearchChanged;

  @override
  ConsumerState<_TranscriptTab> createState() => _TranscriptTabState();
}

class _TranscriptTabState extends ConsumerState<_TranscriptTab> {
  Timer? _poller;

  @override
  void initState() {
    super.initState();
    _poller = Timer.periodic(const Duration(seconds: 5), (_) {
      final lifecycle = WidgetsBinding.instance.lifecycleState;
      if (lifecycle != null && lifecycle != AppLifecycleState.resumed) return;
      final provider = utterancesProvider(widget.dialogId);
      if (!ref.read(provider).isLoading) ref.invalidate(provider);
    });
  }

  @override
  void dispose() {
    _poller?.cancel();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final utterances = ref.watch(utterancesProvider(widget.dialogId));
    final speakers =
        ref.watch(speakersProvider).valueOrNull ?? const <Speaker>[];
    final names = {
      for (final speaker in speakers) speaker.id: speaker.displayName,
    };
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        TextField(
          controller: widget.searchController,
          onChanged: widget.onSearchChanged,
          decoration: InputDecoration(
            hintText: context.l10n.searchTranscript,
            prefixIcon: const Icon(Icons.search_rounded),
            suffixIcon: widget.query.isEmpty
                ? null
                : IconButton(
                    tooltip: context.l10n.close,
                    onPressed: () {
                      widget.searchController.clear();
                      widget.onSearchChanged('');
                    },
                    icon: const Icon(Icons.close_rounded),
                  ),
          ),
        ),
        const SizedBox(height: 14),
        Expanded(
          child: utterances.when(
            loading: () => const Center(child: CircularProgressIndicator()),
            error: (error, stack) => EmptyState(
              icon: Icons.cloud_off_outlined,
              title: context.l10n.errorTitle,
              body: error.toString(),
              action: FilledButton.icon(
                onPressed: () =>
                    ref.invalidate(utterancesProvider(widget.dialogId)),
                icon: const Icon(Icons.refresh_rounded),
                label: Text(context.l10n.retry),
              ),
            ),
            data: (items) {
              final filtered = widget.query.isEmpty
                  ? items
                  : items
                        .where(
                          (item) =>
                              item.text.toLowerCase().contains(widget.query),
                        )
                        .toList();
              if (filtered.isEmpty) {
                return RefreshIndicator(
                  onRefresh: () =>
                      ref.refresh(utterancesProvider(widget.dialogId).future),
                  child: ListView(
                    physics: const AlwaysScrollableScrollPhysics(),
                    children: [
                      EmptyState(
                        icon: widget.query.isEmpty
                            ? Icons.notes_rounded
                            : Icons.search_off_rounded,
                        title: context.l10n.noTranscript,
                        body: context.l10n.noTranscriptBody,
                        action: widget.query.isEmpty
                            ? FilledButton.icon(
                                onPressed: () => context.go(
                                  '/record?dialog=${widget.dialogId}',
                                ),
                                icon: const Icon(Icons.mic_rounded),
                                label: Text(context.l10n.startRecording),
                              )
                            : null,
                      ),
                    ],
                  ),
                );
              }
              return RefreshIndicator(
                onRefresh: () =>
                    ref.refresh(utterancesProvider(widget.dialogId).future),
                child: ListView.separated(
                  physics: const AlwaysScrollableScrollPhysics(),
                  itemCount: filtered.length,
                  separatorBuilder: (context, index) => Divider(
                    height: 24,
                    color: Theme.of(context).colorScheme.outlineVariant,
                  ),
                  itemBuilder: (context, index) => _UtteranceRow(
                    utterance: filtered[index],
                    speakerName:
                        names[filtered[index].speakerId] ??
                        '${context.l10n.speakers} ${index + 1}',
                    query: widget.query,
                  ),
                ),
              );
            },
          ),
        ),
      ],
    );
  }
}

class _UtteranceRow extends StatelessWidget {
  const _UtteranceRow({
    required this.utterance,
    required this.speakerName,
    required this.query,
  });
  final Utterance utterance;
  final String speakerName;
  final String query;

  @override
  Widget build(BuildContext context) {
    final color = utterance.source == 'self' ? AppColors.blue : AppColors.coral;
    final time = DateFormat.Hm().format(utterance.startedAt);
    return Padding(
      padding: const EdgeInsets.symmetric(horizontal: 4),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          CircleAvatar(
            radius: 19,
            backgroundColor: color.withValues(alpha: 0.12),
            child: Text(
              speakerName.isEmpty ? '?' : speakerName[0].toUpperCase(),
              style: TextStyle(color: color, fontWeight: FontWeight.w700),
            ),
          ),
          const SizedBox(width: 12),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  children: [
                    Expanded(
                      child: Text(
                        speakerName,
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: Theme.of(context).textTheme.labelLarge,
                      ),
                    ),
                    const SizedBox(width: 10),
                    Text(
                      time,
                      style: Theme.of(context).textTheme.bodySmall?.copyWith(
                        color: Theme.of(context).colorScheme.onSurfaceVariant,
                      ),
                    ),
                  ],
                ),
                const SizedBox(height: 6),
                SelectableText(
                  utterance.text,
                  style: Theme.of(context).textTheme.bodyLarge,
                ),
                if (utterance.deviceName != null) ...[
                  const SizedBox(height: 7),
                  Text(
                    utterance.deviceName!,
                    style: Theme.of(context).textTheme.bodySmall?.copyWith(
                      color: Theme.of(context).colorScheme.onSurfaceVariant,
                    ),
                  ),
                ],
              ],
            ),
          ),
        ],
      ),
    );
  }
}

class _DialogSpeakersTab extends ConsumerWidget {
  const _DialogSpeakersTab({required this.dialogId});
  final String dialogId;

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final utterances = ref.watch(utterancesProvider(dialogId));
    final speakers = ref.watch(speakersProvider);
    if (utterances.isLoading || speakers.isLoading) {
      return const Center(child: CircularProgressIndicator());
    }
    if (utterances.hasError || speakers.hasError) {
      return EmptyState(
        icon: Icons.error_outline_rounded,
        title: context.l10n.errorTitle,
        body: (utterances.error ?? speakers.error).toString(),
      );
    }
    final items = utterances.value ?? const <Utterance>[];
    final allSpeakers = speakers.value ?? const <Speaker>[];
    final counts = <String, int>{};
    final durations = <String, int>{};
    for (final item in items) {
      final id = item.speakerId ?? 'unknown';
      counts[id] = (counts[id] ?? 0) + 1;
      durations[id] = (durations[id] ?? 0) + item.durationMs;
    }
    final visible = allSpeakers
        .where((item) => counts.containsKey(item.id))
        .toList();
    if (visible.isEmpty) {
      return EmptyState(
        icon: Icons.people_outline_rounded,
        title: context.l10n.noSpeakers,
        body: context.l10n.noTranscriptBody,
      );
    }
    return ListView.separated(
      itemCount: visible.length,
      separatorBuilder: (context, index) => const SizedBox(height: 10),
      itemBuilder: (context, index) {
        final speaker = visible[index];
        final seconds = Duration(
          milliseconds: durations[speaker.id] ?? 0,
        ).inSeconds;
        return Card(
          child: ListTile(
            minTileHeight: 76,
            leading: CircleAvatar(
              backgroundColor: index.isEven
                  ? Theme.of(context).colorScheme.primaryContainer
                  : Theme.of(context).colorScheme.secondaryContainer,
              child: Text(speaker.displayName[0].toUpperCase()),
            ),
            title: Text(speaker.displayName),
            subtitle: Text('${counts[speaker.id]} · ${seconds}s'),
            trailing: IconButton(
              tooltip: context.l10n.renameSpeaker,
              onPressed: () => context.go('/speakers'),
              icon: const Icon(Icons.edit_outlined),
            ),
          ),
        );
      },
    );
  }
}

class _SummaryTab extends ConsumerStatefulWidget {
  const _SummaryTab({required this.dialogId});
  final String dialogId;

  @override
  ConsumerState<_SummaryTab> createState() => _SummaryTabState();
}

class _SummaryTabState extends ConsumerState<_SummaryTab> {
  bool _generating = false;
  int _selected = 0;

  @override
  Widget build(BuildContext context) {
    final summaries = ref.watch(summariesProvider(widget.dialogId));
    return summaries.when(
      loading: () => const Center(child: CircularProgressIndicator()),
      error: (error, stack) => EmptyState(
        icon: Icons.error_outline_rounded,
        title: context.l10n.errorTitle,
        body: error.toString(),
        action: FilledButton.icon(
          onPressed: () => ref.invalidate(summariesProvider(widget.dialogId)),
          icon: const Icon(Icons.refresh_rounded),
          label: Text(context.l10n.retry),
        ),
      ),
      data: (items) {
        if (items.isEmpty) {
          return EmptyState(
            icon: Icons.auto_awesome_outlined,
            title: context.l10n.summaryEmpty,
            body: context.l10n.summaryEmptyBody,
            action: FilledButton.icon(
              onPressed: _generating ? null : _generate,
              icon: _generating
                  ? const SizedBox.square(
                      dimension: 17,
                      child: CircularProgressIndicator(strokeWidth: 2),
                    )
                  : const Icon(Icons.auto_awesome_rounded),
              label: Text(
                _generating
                    ? context.l10n.generating
                    : context.l10n.generateSummary,
              ),
            ),
          );
        }
        final selected = items[_selected.clamp(0, items.length - 1)];
        return Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Row(
              children: [
                Expanded(
                  child: SizedBox(
                    height: 40,
                    child: ListView.separated(
                      scrollDirection: Axis.horizontal,
                      itemCount: items.length,
                      separatorBuilder: (context, index) =>
                          const SizedBox(width: 8),
                      itemBuilder: (context, index) => ChoiceChip(
                        label: Text(
                          '${context.l10n.version} ${items.length - index}',
                        ),
                        selected: _selected == index,
                        onSelected: (_) => setState(() => _selected = index),
                      ),
                    ),
                  ),
                ),
                const SizedBox(width: 12),
                OutlinedButton.icon(
                  onPressed: _generating ? null : _generate,
                  icon: const Icon(Icons.refresh_rounded),
                  label: Text(context.l10n.newVersion),
                ),
              ],
            ),
            const SizedBox(height: 14),
            Expanded(
              child: Card(
                child: SingleChildScrollView(
                  padding: const EdgeInsets.all(22),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: [
                      Row(
                        children: [
                          Expanded(
                            child: Text(
                              context.l10n.summaryTitle,
                              style: Theme.of(context).textTheme.titleLarge,
                            ),
                          ),
                          IconButton(
                            tooltip: context.l10n.copy,
                            onPressed: () async {
                              await Clipboard.setData(
                                ClipboardData(text: selected.text),
                              );
                              if (context.mounted) {
                                ScaffoldMessenger.of(context).showSnackBar(
                                  SnackBar(content: Text(context.l10n.copied)),
                                );
                              }
                            },
                            icon: const Icon(Icons.copy_rounded),
                          ),
                        ],
                      ),
                      const SizedBox(height: 16),
                      SelectableText(
                        selected.text,
                        style: Theme.of(
                          context,
                        ).textTheme.bodyLarge?.copyWith(height: 1.65),
                      ),
                      const SizedBox(height: 18),
                      Text(
                        '${selected.modelLabel} · ${DateFormat.yMMMd().add_Hm().format(selected.completedAt)}',
                        style: Theme.of(context).textTheme.bodySmall?.copyWith(
                          color: Theme.of(context).colorScheme.onSurfaceVariant,
                        ),
                      ),
                    ],
                  ),
                ),
              ),
            ),
          ],
        );
      },
    );
  }

  Future<void> _generate() async {
    setState(() => _generating = true);
    try {
      await ref.read(repositoryProvider).generateSummary(widget.dialogId);
      ref.invalidate(summariesProvider(widget.dialogId));
      setState(() => _selected = 0);
    } on FeatureUnavailableException {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(content: Text(context.l10n.featureUnavailable)),
        );
      }
    } catch (error) {
      if (mounted) {
        ScaffoldMessenger.of(
          context,
        ).showSnackBar(SnackBar(content: Text(error.toString())));
      }
    } finally {
      if (mounted) setState(() => _generating = false);
    }
  }
}

class _ExportTab extends ConsumerWidget {
  const _ExportTab({
    required this.dialog,
    required this.format,
    required this.timestamps,
    required this.speakerNames,
    required this.onFormatChanged,
    required this.onTimestampsChanged,
    required this.onSpeakerNamesChanged,
  });
  final ConversationDialog dialog;
  final _ExportFormat format;
  final bool timestamps;
  final bool speakerNames;
  final ValueChanged<_ExportFormat> onFormatChanged;
  final ValueChanged<bool> onTimestampsChanged;
  final ValueChanged<bool> onSpeakerNamesChanged;

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final utterances = ref.watch(utterancesProvider(dialog.id));
    final speakers =
        ref.watch(speakersProvider).valueOrNull ?? const <Speaker>[];
    return utterances.when(
      loading: () => const Center(child: CircularProgressIndicator()),
      error: (error, stack) => EmptyState(
        icon: Icons.error_outline_rounded,
        title: context.l10n.errorTitle,
        body: error.toString(),
      ),
      data: (items) {
        final text = _buildExport(items, speakers);
        final compact = MediaQuery.sizeOf(context).width < 720;
        final controls = _ExportControls(
          format: format,
          timestamps: timestamps,
          speakerNames: speakerNames,
          onFormatChanged: onFormatChanged,
          onTimestampsChanged: onTimestampsChanged,
          onSpeakerNamesChanged: onSpeakerNamesChanged,
          onCopy: () => _copy(context, text),
          onShare: () => _share(text),
          onDownload: () => _download(text),
        );
        final preview = Card(
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Padding(
                padding: const EdgeInsets.all(16),
                child: Text(
                  context.l10n.exportPreview,
                  style: Theme.of(context).textTheme.titleMedium,
                ),
              ),
              const Divider(),
              Expanded(
                child: SingleChildScrollView(
                  padding: const EdgeInsets.all(18),
                  child: SelectableText(
                    text,
                    style: Theme.of(context).textTheme.bodyMedium?.copyWith(
                      fontFamily: 'monospace',
                      height: 1.55,
                    ),
                  ),
                ),
              ),
            ],
          ),
        );
        if (compact) {
          return ListView(
            children: [
              controls,
              const SizedBox(height: 14),
              SizedBox(height: 420, child: preview),
            ],
          );
        }
        return Row(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            SizedBox(width: 310, child: controls),
            const SizedBox(width: 16),
            Expanded(child: preview),
          ],
        );
      },
    );
  }

  String _buildExport(List<Utterance> utterances, List<Speaker> speakers) {
    final names = {for (final item in speakers) item.id: item.displayName};
    final buffer = StringBuffer();
    if (format == _ExportFormat.markdown) {
      buffer.writeln('# ${dialog.title}\n');
      buffer.writeln(
        '_${DateFormat.yMMMMd().add_Hm().format(dialog.startedAt)}_\n',
      );
    } else {
      buffer.writeln(dialog.title);
      buffer.writeln(DateFormat.yMMMMd().add_Hm().format(dialog.startedAt));
      buffer.writeln();
    }
    for (final item in utterances) {
      final prefix = <String>[
        if (timestamps) DateFormat.Hm().format(item.startedAt),
        if (speakerNames) names[item.speakerId] ?? 'Speaker',
      ].join(' · ');
      if (format == _ExportFormat.markdown) {
        if (prefix.isNotEmpty) buffer.writeln('**$prefix**');
        buffer.writeln('${item.text}\n');
      } else {
        buffer.writeln(prefix.isEmpty ? item.text : '$prefix  ${item.text}');
        buffer.writeln();
      }
    }
    return buffer.toString().trim();
  }

  Future<void> _copy(BuildContext context, String text) async {
    await Clipboard.setData(ClipboardData(text: text));
    if (context.mounted) {
      ScaffoldMessenger.of(
        context,
      ).showSnackBar(SnackBar(content: Text(context.l10n.copied)));
    }
  }

  Future<void> _share(String text) =>
      SharePlus.instance.share(ShareParams(text: text, subject: dialog.title));

  Future<void> _download(String text) {
    final extension = format == _ExportFormat.markdown ? 'md' : 'txt';
    final safeName = dialog.title.replaceAll(RegExp(r'[^A-Za-z0-9_-]+'), '_');
    return SharePlus.instance.share(
      ShareParams(
        files: [
          XFile.fromData(
            Uint8List.fromList(utf8.encode(text)),
            mimeType: format == _ExportFormat.markdown
                ? 'text/markdown'
                : 'text/plain',
          ),
        ],
        fileNameOverrides: ['$safeName.$extension'],
        downloadFallbackEnabled: true,
      ),
    );
  }
}

class _ExportControls extends StatelessWidget {
  const _ExportControls({
    required this.format,
    required this.timestamps,
    required this.speakerNames,
    required this.onFormatChanged,
    required this.onTimestampsChanged,
    required this.onSpeakerNamesChanged,
    required this.onCopy,
    required this.onShare,
    required this.onDownload,
  });
  final _ExportFormat format;
  final bool timestamps;
  final bool speakerNames;
  final ValueChanged<_ExportFormat> onFormatChanged;
  final ValueChanged<bool> onTimestampsChanged;
  final ValueChanged<bool> onSpeakerNamesChanged;
  final VoidCallback onCopy;
  final VoidCallback onShare;
  final VoidCallback onDownload;

  @override
  Widget build(BuildContext context) {
    return Card(
      child: SingleChildScrollView(
        padding: const EdgeInsets.all(18),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Text(
              context.l10n.exportTitle,
              style: Theme.of(context).textTheme.titleLarge,
            ),
            const SizedBox(height: 7),
            Text(
              context.l10n.exportBody,
              style: Theme.of(context).textTheme.bodyMedium?.copyWith(
                color: Theme.of(context).colorScheme.onSurfaceVariant,
              ),
            ),
            const SizedBox(height: 18),
            SegmentedButton<_ExportFormat>(
              segments: [
                ButtonSegment(
                  value: _ExportFormat.text,
                  icon: const Icon(Icons.text_snippet_outlined),
                  label: Text(context.l10n.plainText),
                ),
                ButtonSegment(
                  value: _ExportFormat.markdown,
                  icon: const Icon(Icons.tag_rounded),
                  label: Text(context.l10n.markdown),
                ),
              ],
              selected: {format},
              onSelectionChanged: (values) => onFormatChanged(values.first),
              showSelectedIcon: false,
            ),
            const SizedBox(height: 14),
            SwitchListTile(
              contentPadding: EdgeInsets.zero,
              title: Text(context.l10n.includeTimestamps),
              value: timestamps,
              onChanged: onTimestampsChanged,
            ),
            SwitchListTile(
              contentPadding: EdgeInsets.zero,
              title: Text(context.l10n.includeSpeakers),
              value: speakerNames,
              onChanged: onSpeakerNamesChanged,
            ),
            const SizedBox(height: 16),
            FilledButton.icon(
              onPressed: onDownload,
              icon: const Icon(Icons.download_rounded),
              label: Text(context.l10n.download),
            ),
            const SizedBox(height: 8),
            OutlinedButton.icon(
              onPressed: onShare,
              icon: const Icon(Icons.ios_share_rounded),
              label: Text(context.l10n.share),
            ),
            const SizedBox(height: 8),
            TextButton.icon(
              onPressed: onCopy,
              icon: const Icon(Icons.copy_rounded),
              label: Text(context.l10n.copy),
            ),
          ],
        ),
      ),
    );
  }
}
