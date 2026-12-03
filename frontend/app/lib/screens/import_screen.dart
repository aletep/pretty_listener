import 'package:file_selector/file_selector.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';

import '../core/audio_metadata.dart';
import '../core/context_extensions.dart';
import '../state/app_state.dart';
import '../widgets/common.dart';

const maxCloudImportBytes = 25 * 1024 * 1024;

class ImportScreen extends ConsumerStatefulWidget {
  const ImportScreen({super.key});

  @override
  ConsumerState<ImportScreen> createState() => _ImportScreenState();
}

class _ImportScreenState extends ConsumerState<ImportScreen> {
  XFile? _file;
  int _fileSize = 0;
  bool _importing = false;
  String? _error;

  @override
  Widget build(BuildContext context) {
    return PageFrame(
      maxWidth: 900,
      child: SingleChildScrollView(
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            PageHeading(
              title: context.l10n.importTitle,
              subtitle: context.l10n.importSubtitle,
            ),
            const SizedBox(height: 24),
            Card(
              child: Padding(
                padding: EdgeInsets.all(
                  MediaQuery.sizeOf(context).width < 600 ? 20 : 34,
                ),
                child: Column(
                  children: [
                    Container(
                      width: 72,
                      height: 72,
                      decoration: BoxDecoration(
                        color: Theme.of(context).colorScheme.primaryContainer,
                        borderRadius: BorderRadius.circular(8),
                      ),
                      child: Icon(
                        Icons.audio_file_outlined,
                        size: 34,
                        color: Theme.of(context).colorScheme.onPrimaryContainer,
                      ),
                    ),
                    const SizedBox(height: 20),
                    Text(
                      context.l10n.chooseFile,
                      textAlign: TextAlign.center,
                      style: Theme.of(context).textTheme.titleLarge,
                    ),
                    const SizedBox(height: 8),
                    ConstrainedBox(
                      constraints: const BoxConstraints(maxWidth: 560),
                      child: Text(
                        ref.watch(repositoryProvider).isDemo
                            ? context.l10n.supportedFiles
                            : context.l10n.cloudSupportedFiles,
                        textAlign: TextAlign.center,
                        style: Theme.of(context).textTheme.bodyMedium?.copyWith(
                          color: Theme.of(context).colorScheme.onSurfaceVariant,
                        ),
                      ),
                    ),
                    const SizedBox(height: 22),
                    OutlinedButton.icon(
                      onPressed: _importing ? null : _pickFile,
                      icon: const Icon(Icons.folder_open_rounded),
                      label: Text(context.l10n.chooseFile),
                    ),
                    if (_file != null) ...[
                      const SizedBox(height: 22),
                      Container(
                        padding: const EdgeInsets.all(14),
                        decoration: BoxDecoration(
                          color: Theme.of(
                            context,
                          ).colorScheme.surfaceContainerLow,
                          border: Border.all(
                            color: Theme.of(context).colorScheme.outlineVariant,
                          ),
                          borderRadius: BorderRadius.circular(7),
                        ),
                        child: Row(
                          children: [
                            const Icon(Icons.graphic_eq_rounded),
                            const SizedBox(width: 12),
                            Expanded(
                              child: Column(
                                crossAxisAlignment: CrossAxisAlignment.start,
                                children: [
                                  Text(
                                    _file!.name,
                                    maxLines: 2,
                                    overflow: TextOverflow.ellipsis,
                                    style: Theme.of(
                                      context,
                                    ).textTheme.labelLarge,
                                  ),
                                  const SizedBox(height: 3),
                                  Text(
                                    _formatBytes(_fileSize),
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
                            IconButton(
                              tooltip: context.l10n.delete,
                              onPressed: _importing
                                  ? null
                                  : () => setState(() {
                                      _file = null;
                                      _fileSize = 0;
                                    }),
                              icon: const Icon(Icons.close_rounded),
                            ),
                          ],
                        ),
                      ),
                      const SizedBox(height: 18),
                      FilledButton.icon(
                        onPressed: _importing ? null : _importFile,
                        icon: _importing
                            ? const SizedBox.square(
                                dimension: 18,
                                child: CircularProgressIndicator(
                                  strokeWidth: 2,
                                ),
                              )
                            : const Icon(Icons.cloud_upload_outlined),
                        label: Text(
                          _importing
                              ? context.l10n.importing
                              : context.l10n.navImport,
                        ),
                      ),
                    ],
                    if (_error != null) ...[
                      const SizedBox(height: 18),
                      Text(
                        _error!,
                        textAlign: TextAlign.center,
                        style: TextStyle(
                          color: Theme.of(context).colorScheme.error,
                        ),
                      ),
                    ],
                  ],
                ),
              ),
            ),
            const SizedBox(height: 14),
            Container(
              padding: const EdgeInsets.all(14),
              decoration: BoxDecoration(
                border: Border.all(
                  color: Theme.of(context).colorScheme.outlineVariant,
                ),
                borderRadius: BorderRadius.circular(7),
              ),
              child: Row(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  const Icon(Icons.cloud_outlined, size: 20),
                  const SizedBox(width: 10),
                  Expanded(child: Text(context.l10n.recordSubtitle)),
                ],
              ),
            ),
          ],
        ),
      ),
    );
  }

  Future<void> _pickFile() async {
    const audioTypes = XTypeGroup(
      label: 'Audio',
      extensions: ['wav', 'flac', 'mp3', 'm4a', 'ogg'],
      mimeTypes: [
        'audio/wav',
        'audio/flac',
        'audio/mpeg',
        'audio/mp4',
        'audio/ogg',
      ],
    );
    final file = await openFile(acceptedTypeGroups: [audioTypes]);
    if (file == null) return;
    final length = await file.length();
    if (!mounted) return;
    setState(() {
      _file = file;
      _fileSize = length;
      _error = null;
    });
  }

  Future<void> _importFile() async {
    final file = _file;
    if (file == null || _importing) return;
    final repository = ref.read(repositoryProvider);
    final extension = file.name.contains('.')
        ? file.name.split('.').last.toLowerCase()
        : '';
    if (!repository.isDemo && !const {'wav', 'flac'}.contains(extension)) {
      setState(() => _error = context.l10n.featureUnavailable);
      return;
    }
    setState(() {
      _importing = true;
      _error = null;
    });
    try {
      // Validate before loading large audio into memory or creating a dialog.
      final length = await file.length();
      if (!mounted) return;
      if (!repository.isDemo && length > maxCloudImportBytes) {
        setState(() => _error = context.l10n.importTooLarge);
        return;
      }
      final bytes = await file.readAsBytes();
      if (!mounted) return;
      if (bytes.isEmpty) {
        setState(() => _error = context.l10n.importFailed);
        return;
      }
      final metadata = AudioMetadata.parse(extension, bytes);
      final title = file.name.replaceFirst(RegExp(r'\.[^.]+$'), '');
      final dialog = await repository.createDialog(title);
      final session = await repository.createTranscriptionSession(
        dialog.id,
        kind: 'media_file',
        language: ref.read(localeProvider).effectiveCode,
      );
      final now = DateTime.now();
      await repository.uploadAudioChunk(
        session: session,
        sequenceNo: 0,
        bytes: bytes,
        startedAt: now,
        endedAt: now.add(metadata.duration),
        codec: const {'wav', 'flac'}.contains(extension) ? extension : 'wav',
        contentType: switch (extension) {
          'flac' => 'audio/flac',
          'mp3' => 'audio/mpeg',
          'm4a' => 'audio/mp4',
          'ogg' => 'audio/ogg',
          _ => 'audio/wav',
        },
        sampleRate: metadata.sampleRate,
        channels: metadata.channels,
        deviceName: file.name,
      );
      await repository.finishTranscription(session);
      refreshDialogData(ref, dialog.id);
      if (mounted) context.go('/dialogs/${dialog.id}/transcript');
    } catch (error) {
      if (mounted) setState(() => _error = error.toString());
    } finally {
      if (mounted) setState(() => _importing = false);
    }
  }

  String _formatBytes(int bytes) {
    if (bytes < 1024) return '$bytes B';
    if (bytes < 1024 * 1024) return '${(bytes / 1024).toStringAsFixed(1)} KB';
    return '${(bytes / (1024 * 1024)).toStringAsFixed(1)} MB';
  }
}
