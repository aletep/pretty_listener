import 'dart:async';
import 'dart:math';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:intl/intl.dart';
import 'package:record/record.dart';

import '../core/app_theme.dart';
import '../core/context_extensions.dart';
import '../models/models.dart';
import '../data/audio_upload_queue.dart';
import '../state/app_state.dart';
import '../widgets/common.dart';

enum _RecordingState {
  ready,
  starting,
  recording,
  paused,
  uploading,
  finished,
  failed,
}

class RecordScreen extends ConsumerStatefulWidget {
  const RecordScreen({super.key, this.initialDialogId});
  final String? initialDialogId;

  @override
  ConsumerState<RecordScreen> createState() => _RecordScreenState();
}

class _RecordScreenState extends ConsumerState<RecordScreen> {
  static const _sampleRate = 16000;
  static const _chunkBytes = _sampleRate * 2 * 5;

  final AudioRecorder _recorder = AudioRecorder();
  final BytesBuilder _buffer = BytesBuilder(copy: false);
  final TextEditingController _titleController = TextEditingController();
  StreamSubscription<Uint8List>? _subscription;
  Timer? _clock;
  Timer? _poller;
  final AudioUploadQueue _uploads = AudioUploadQueue();
  _RecordingState _state = _RecordingState.ready;
  TranscriptionSession? _session;
  String? _dialogId;
  DateTime? _chunkStartedAt;
  DateTime _lastMeterUpdate = DateTime.fromMillisecondsSinceEpoch(0);
  Duration _elapsed = Duration.zero;
  int _sequence = 0;
  int get _pendingUploads => _uploads.length;
  double _level = 0.08;
  String? _error;

  bool get _active =>
      _state == _RecordingState.recording || _state == _RecordingState.paused;

  @override
  void initState() {
    super.initState();
    _dialogId = widget.initialDialogId;
  }

  @override
  void dispose() {
    _clock?.cancel();
    _poller?.cancel();
    unawaited(_subscription?.cancel());
    unawaited(_recorder.dispose());
    _titleController.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final title = _state == _RecordingState.recording
        ? context.l10n.recording
        : context.l10n.recordingReady;
    return PageFrame(
      maxWidth: 940,
      child: SingleChildScrollView(
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            PageHeading(
              title: context.l10n.recordTitle,
              subtitle: context.l10n.recordSubtitle,
            ),
            const SizedBox(height: 24),
            Card(
              child: Padding(
                padding: EdgeInsets.all(
                  MediaQuery.sizeOf(context).width < 600 ? 18 : 30,
                ),
                child: Column(
                  children: [
                    Row(
                      children: [
                        StatusPill(
                          label: title,
                          icon: _active
                              ? Icons.graphic_eq_rounded
                              : Icons.mic_none_rounded,
                          color: _active
                              ? AppColors.coral
                              : Theme.of(context).colorScheme.primary,
                        ),
                        const Spacer(),
                        if (_pendingUploads > 0)
                          StatusPill(
                            label: context.l10n.uploading,
                            icon: Icons.cloud_upload_outlined,
                          ),
                      ],
                    ),
                    const SizedBox(height: 34),
                    Text(
                      _formatDuration(_elapsed),
                      style: Theme.of(context).textTheme.displaySmall?.copyWith(
                        fontWeight: FontWeight.w700,
                        fontFeatures: const [FontFeature.tabularFigures()],
                      ),
                    ),
                    const SizedBox(height: 26),
                    SizedBox(
                      height: 82,
                      width: double.infinity,
                      child: CustomPaint(
                        painter: _WaveformPainter(
                          level: _level,
                          active: _state == _RecordingState.recording,
                          color: _state == _RecordingState.recording
                              ? AppColors.coral
                              : Theme.of(context).colorScheme.primary,
                          idleColor: Theme.of(
                            context,
                          ).colorScheme.outlineVariant,
                        ),
                      ),
                    ),
                    const SizedBox(height: 30),
                    if (_state == _RecordingState.ready &&
                        _dialogId == null) ...[
                      TextField(
                        controller: _titleController,
                        maxLength: 500,
                        decoration: InputDecoration(
                          labelText: context.l10n.dialogTitle,
                          hintText:
                              '${context.l10n.recordTitle} · ${DateFormat.Hm().format(DateTime.now())}',
                        ),
                      ),
                      const SizedBox(height: 8),
                    ],
                    _RecordingControls(
                      state: _state,
                      onStart: _start,
                      onStop: _stop,
                      onPause: _pause,
                      onResume: _resume,
                      onRetry: _session == null ? null : _finishUpload,
                    ),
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
                    if (_state == _RecordingState.finished) ...[
                      const SizedBox(height: 20),
                      Text(
                        context.l10n.recordingFinished,
                        textAlign: TextAlign.center,
                        style: Theme.of(context).textTheme.bodyLarge,
                      ),
                      const SizedBox(height: 16),
                      FilledButton.icon(
                        onPressed: () =>
                            context.go('/dialogs/$_dialogId/transcript'),
                        icon: const Icon(Icons.notes_rounded),
                        label: Text(context.l10n.transcript),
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
                color: Theme.of(context).colorScheme.surfaceContainerLow,
                border: Border.all(
                  color: Theme.of(context).colorScheme.outlineVariant,
                ),
                borderRadius: BorderRadius.circular(7),
              ),
              child: Row(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  const Icon(Icons.privacy_tip_outlined, size: 20),
                  const SizedBox(width: 10),
                  Expanded(child: Text(context.l10n.recordingPrivacy)),
                ],
              ),
            ),
          ],
        ),
      ),
    );
  }

  Future<void> _start() async {
    if (_active ||
        _state == _RecordingState.starting ||
        _state == _RecordingState.uploading) {
      return;
    }
    if (_uploads.length > 0) return;
    final l10n = context.l10n;
    setState(() {
      _state = _RecordingState.starting;
      _session = null;
      _error = null;
      _elapsed = Duration.zero;
      _sequence = 0;
      _level = 0.08;
    });
    try {
      if (!await _recorder.hasPermission()) {
        throw StateError(l10n.microphonePermission);
      }
      if (!mounted) return;
      final repository = ref.read(repositoryProvider);
      if (_dialogId == null) {
        final rawTitle = _titleController.text.trim();
        final title = rawTitle.isEmpty
            ? '${l10n.recordTitle} · ${DateFormat.Hm().format(DateTime.now())}'
            : rawTitle;
        final dialog = await repository.createDialog(title);
        if (!mounted) return;
        _dialogId = dialog.id;
        ref.invalidate(dialogsProvider);
      }
      _session = await repository.createTranscriptionSession(
        _dialogId!,
        kind: 'live',
        language: ref.read(localeProvider).effectiveCode,
      );
      if (!mounted) return;
      final stream = await _recorder.startStream(
        const RecordConfig(
          encoder: AudioEncoder.pcm16bits,
          sampleRate: _sampleRate,
          numChannels: 1,
          autoGain: true,
          echoCancel: true,
          noiseSuppress: true,
          streamBufferSize: 4096,
        ),
      );
      if (!mounted) return;
      _chunkStartedAt = DateTime.now();
      _subscription = stream.listen(_onAudioData, onError: _onStreamError);
      _clock = Timer.periodic(const Duration(seconds: 1), (_) {
        if (mounted && _state == _RecordingState.recording) {
          setState(() => _elapsed += const Duration(seconds: 1));
        }
      });
      _poller = Timer.periodic(const Duration(seconds: 5), (_) {
        if (mounted && _dialogId != null) {
          ref.invalidate(utterancesProvider(_dialogId!));
        }
      });
      setState(() => _state = _RecordingState.recording);
    } catch (error) {
      if (!mounted) return;
      setState(() {
        _state = _RecordingState.failed;
        _error = error.toString();
      });
    }
  }

  void _onAudioData(Uint8List data) {
    _buffer.add(data);
    final now = DateTime.now();
    if (now.difference(_lastMeterUpdate) > const Duration(milliseconds: 80)) {
      _lastMeterUpdate = now;
      final level = _pcmLevel(data);
      if (mounted) setState(() => _level = level);
    }
    if (_buffer.length >= _chunkBytes) _queueChunk(now);
  }

  void _queueChunk(DateTime endedAt) {
    if (_buffer.length == 0 || _session == null) return;
    final bytes = _buffer.takeBytes();
    final startedAt =
        _chunkStartedAt ?? endedAt.subtract(const Duration(seconds: 5));
    _chunkStartedAt = endedAt;
    final sequence = _sequence++;
    final repository = ref.read(repositoryProvider);
    final session = _session!;
    _uploads.add(
      () => repository.uploadAudioChunk(
        session: session,
        sequenceNo: sequence,
        bytes: bytes,
        startedAt: startedAt,
        endedAt: endedAt,
        codec: 'pcm',
        contentType: 'audio/L16',
        sampleRate: _sampleRate,
        deviceName: 'Flutter client',
      ),
    );
    if (mounted) setState(() {});
    unawaited(_drainUploads());
  }

  Future<void> _drainUploads() async {
    try {
      await _uploads.drain();
      if (mounted) setState(() => _error = null);
    } catch (error) {
      // Retain the failed chunk and its successors for the next drain/retry.
      if (mounted) setState(() => _error = error.toString());
    }
  }

  Future<void> _pause() async {
    await _recorder.pause();
    _queueChunk(DateTime.now());
    if (mounted) setState(() => _state = _RecordingState.paused);
  }

  Future<void> _resume() async {
    await _recorder.resume();
    _chunkStartedAt = DateTime.now();
    if (mounted) setState(() => _state = _RecordingState.recording);
  }

  Future<void> _stop() async {
    if (!_active || _session == null) return;
    setState(() => _state = _RecordingState.uploading);
    _clock?.cancel();
    _poller?.cancel();
    await _recorder.stop();
    await _subscription?.cancel();
    _queueChunk(DateTime.now());
    await _finishUpload();
  }

  Future<void> _finishUpload() async {
    if (_session == null) return;
    setState(() {
      _state = _RecordingState.uploading;
      _error = null;
    });
    try {
      await _uploads.drain();
      await ref.read(repositoryProvider).finishTranscription(_session!);
      if (_dialogId != null) refreshDialogData(ref, _dialogId!);
      if (mounted) setState(() => _state = _RecordingState.finished);
    } catch (error) {
      if (mounted) {
        setState(() {
          _state = _RecordingState.failed;
          _error = error.toString();
        });
      }
    }
  }

  void _onStreamError(Object error, StackTrace stack) {
    if (!mounted || !_active) return;
    unawaited(_stopAfterStreamError(error));
  }

  Future<void> _stopAfterStreamError(Object error) async {
    setState(() => _state = _RecordingState.uploading);
    _clock?.cancel();
    _poller?.cancel();
    try {
      await _recorder.stop();
      await _subscription?.cancel();
    } catch (_) {
      // Preserve the original capture error and the audio already received.
    }
    if (!mounted) return;
    _queueChunk(DateTime.now());
    setState(() {
      _state = _RecordingState.failed;
      _error = error.toString();
    });
  }

  double _pcmLevel(Uint8List bytes) {
    if (bytes.length < 2) return 0.05;
    var sum = 0.0;
    var samples = 0;
    for (var index = 0; index + 1 < bytes.length; index += 8) {
      var value = bytes[index] | (bytes[index + 1] << 8);
      if (value >= 32768) value -= 65536;
      sum += value * value;
      samples++;
    }
    if (samples == 0) return 0.05;
    final rms = sqrt(sum / samples) / 32768;
    return (rms * 7).clamp(0.05, 1.0);
  }

  String _formatDuration(Duration duration) {
    final hours = duration.inHours.toString().padLeft(2, '0');
    final minutes = (duration.inMinutes % 60).toString().padLeft(2, '0');
    final seconds = (duration.inSeconds % 60).toString().padLeft(2, '0');
    return '$hours:$minutes:$seconds';
  }
}

class _RecordingControls extends StatelessWidget {
  const _RecordingControls({
    required this.state,
    required this.onStart,
    required this.onStop,
    required this.onPause,
    required this.onResume,
    required this.onRetry,
  });
  final _RecordingState state;
  final VoidCallback onStart;
  final VoidCallback onStop;
  final VoidCallback onPause;
  final VoidCallback onResume;
  final VoidCallback? onRetry;

  @override
  Widget build(BuildContext context) {
    if (state == _RecordingState.failed && onRetry != null) {
      return FilledButton.icon(
        onPressed: onRetry,
        icon: const Icon(Icons.refresh),
        label: Text(context.l10n.retry),
      );
    }
    if (state == _RecordingState.uploading ||
        state == _RecordingState.starting) {
      return Column(
        children: [
          const CircularProgressIndicator(),
          const SizedBox(height: 12),
          Text(context.l10n.uploading),
        ],
      );
    }
    if (state == _RecordingState.recording || state == _RecordingState.paused) {
      return Row(
        mainAxisAlignment: MainAxisAlignment.center,
        children: [
          IconButton.filledTonal(
            tooltip: state == _RecordingState.paused
                ? context.l10n.resume
                : context.l10n.pause,
            onPressed: state == _RecordingState.paused ? onResume : onPause,
            icon: Icon(
              state == _RecordingState.paused
                  ? Icons.play_arrow_rounded
                  : Icons.pause_rounded,
            ),
          ),
          const SizedBox(width: 18),
          SizedBox.square(
            dimension: 66,
            child: IconButton.filled(
              tooltip: context.l10n.stop,
              style: IconButton.styleFrom(
                backgroundColor: AppColors.coral,
                foregroundColor: Colors.white,
              ),
              onPressed: onStop,
              icon: const Icon(Icons.stop_rounded, size: 30),
            ),
          ),
        ],
      );
    }
    return SizedBox.square(
      dimension: 72,
      child: IconButton.filled(
        tooltip: context.l10n.start,
        onPressed: onStart,
        icon: const Icon(Icons.mic_rounded, size: 32),
      ),
    );
  }
}

class _WaveformPainter extends CustomPainter {
  const _WaveformPainter({
    required this.level,
    required this.active,
    required this.color,
    required this.idleColor,
  });
  final double level;
  final bool active;
  final Color color;
  final Color idleColor;

  @override
  void paint(Canvas canvas, Size size) {
    const bars = 45;
    final width = size.width / bars;
    final center = size.height / 2;
    final paint = Paint()
      ..color = active ? color : idleColor
      ..strokeWidth = max(2, width * 0.38)
      ..strokeCap = StrokeCap.round;
    for (var index = 0; index < bars; index++) {
      final wave = (sin(index * 0.73) + sin(index * 0.21 + 1.4)) / 2;
      final envelope = 0.34 + 0.66 * sin(pi * index / (bars - 1));
      final amplitude = active
          ? (10 + (22 + 24 * level) * wave.abs()) * envelope
          : (5 + 5 * wave.abs());
      final x = width * index + width / 2;
      canvas.drawLine(
        Offset(x, center - amplitude),
        Offset(x, center + amplitude),
        paint,
      );
    }
  }

  @override
  bool shouldRepaint(covariant _WaveformPainter oldDelegate) =>
      oldDelegate.level != level ||
      oldDelegate.active != active ||
      oldDelegate.color != color;
}
