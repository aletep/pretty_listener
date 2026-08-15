import 'package:flutter/foundation.dart';

DateTime _date(Object? value, [DateTime? fallback]) {
  if (value is String) {
    return DateTime.tryParse(value)?.toLocal() ?? fallback ?? DateTime.now();
  }
  return fallback ?? DateTime.now();
}

int _integer(Object? value, [int fallback = 1]) =>
    value is num ? value.toInt() : fallback;

@immutable
class AppUser {
  const AppUser({
    required this.id,
    required this.name,
    required this.email,
    required this.provider,
    this.avatarUrl,
    this.isDemo = false,
  });

  final String id;
  final String name;
  final String email;
  final String provider;
  final String? avatarUrl;
  final bool isDemo;
}

@immutable
class ConversationDialog {
  const ConversationDialog({
    required this.id,
    required this.title,
    required this.startedAt,
    required this.updatedAt,
    this.serverVersion = 1,
    this.originDeviceId,
    this.isProcessing = false,
  });

  factory ConversationDialog.fromJson(Map<String, dynamic> json) {
    final startedAt = _date(json['started_at']);
    return ConversationDialog(
      id: json['id'].toString(),
      title: json['title']?.toString() ?? '',
      startedAt: startedAt,
      updatedAt: _date(json['updated_at'], startedAt),
      serverVersion: _integer(json['server_version']),
      originDeviceId: json['origin_device_id']?.toString(),
      isProcessing: json['is_processing'] == true,
    );
  }

  final String id;
  final String title;
  final DateTime startedAt;
  final DateTime updatedAt;
  final int serverVersion;
  final String? originDeviceId;
  final bool isProcessing;

  ConversationDialog copyWith({
    String? title,
    DateTime? updatedAt,
    int? serverVersion,
    bool? isProcessing,
  }) {
    return ConversationDialog(
      id: id,
      title: title ?? this.title,
      startedAt: startedAt,
      updatedAt: updatedAt ?? this.updatedAt,
      serverVersion: serverVersion ?? this.serverVersion,
      originDeviceId: originDeviceId,
      isProcessing: isProcessing ?? this.isProcessing,
    );
  }

  Map<String, dynamic> toJson() => {
    'id': id,
    'title': title,
    'started_at': startedAt.toUtc().toIso8601String(),
    'updated_at': updatedAt.toUtc().toIso8601String(),
    'server_version': serverVersion,
    'origin_device_id': originDeviceId,
    'is_processing': isProcessing,
  };
}

@immutable
class Utterance {
  const Utterance({
    required this.id,
    required this.dialogId,
    required this.source,
    required this.sequenceNo,
    required this.startedAt,
    required this.endedAt,
    required this.text,
    required this.durationMs,
    this.speakerId,
    this.deviceName,
    this.language,
  });

  factory Utterance.fromJson(Map<String, dynamic> json) {
    final startedAt = _date(json['started_at']);
    final endedAt = _date(json['ended_at'], startedAt);
    return Utterance(
      id: json['id'].toString(),
      dialogId: json['dialog_id'].toString(),
      source: json['source']?.toString() ?? 'remote',
      sequenceNo: _integer(json['sequence_no'], 0),
      speakerId: json['speaker_id']?.toString(),
      deviceName: json['device_name']?.toString(),
      startedAt: startedAt,
      endedAt: endedAt,
      language: json['language']?.toString(),
      text: json['text']?.toString() ?? '',
      durationMs: _integer(
        json['duration_ms'],
        endedAt.difference(startedAt).inMilliseconds,
      ),
    );
  }

  final String id;
  final String dialogId;
  final String source;
  final int sequenceNo;
  final String? speakerId;
  final String? deviceName;
  final DateTime startedAt;
  final DateTime endedAt;
  final String? language;
  final String text;
  final int durationMs;

  Map<String, dynamic> toJson() => {
    'id': id,
    'dialog_id': dialogId,
    'source': source,
    'sequence_no': sequenceNo,
    'speaker_id': speakerId,
    'device_name': deviceName,
    'started_at': startedAt.toUtc().toIso8601String(),
    'ended_at': endedAt.toUtc().toIso8601String(),
    'language': language,
    'text': text,
    'duration_ms': durationMs,
  };
}

@immutable
class Speaker {
  const Speaker({
    required this.id,
    required this.displayName,
    required this.updatedAt,
    this.serverVersion = 1,
    this.canonicalSpeakerId,
  });

  factory Speaker.fromJson(Map<String, dynamic> json) => Speaker(
    id: json['id'].toString(),
    displayName: json['display_name']?.toString() ?? '',
    updatedAt: _date(json['updated_at']),
    serverVersion: _integer(json['server_version']),
    canonicalSpeakerId: json['canonical_speaker_id']?.toString(),
  );

  final String id;
  final String displayName;
  final DateTime updatedAt;
  final int serverVersion;
  final String? canonicalSpeakerId;

  Speaker copyWith({String? displayName, int? serverVersion}) => Speaker(
    id: id,
    displayName: displayName ?? this.displayName,
    updatedAt: DateTime.now(),
    serverVersion: serverVersion ?? this.serverVersion,
    canonicalSpeakerId: canonicalSpeakerId,
  );

  Map<String, dynamic> toJson() => {
    'id': id,
    'display_name': displayName,
    'updated_at': updatedAt.toUtc().toIso8601String(),
    'server_version': serverVersion,
    'canonical_speaker_id': canonicalSpeakerId,
  };
}

@immutable
class DialogSummary {
  const DialogSummary({
    required this.id,
    required this.dialogId,
    required this.text,
    required this.model,
    required this.modelLabel,
    required this.promptVersion,
    required this.sourceUtteranceCount,
    required this.completedAt,
  });

  factory DialogSummary.fromJson(Map<String, dynamic> json) => DialogSummary(
    id: json['id'].toString(),
    dialogId: json['dialog_id'].toString(),
    text: json['text']?.toString() ?? '',
    model: json['model']?.toString() ?? '',
    modelLabel: json['model_label']?.toString() ?? '',
    promptVersion: json['prompt_version']?.toString() ?? '',
    sourceUtteranceCount: _integer(json['source_utterance_count'], 0),
    completedAt: _date(json['completed_at']),
  );

  final String id;
  final String dialogId;
  final String text;
  final String model;
  final String modelLabel;
  final String promptVersion;
  final int sourceUtteranceCount;
  final DateTime completedAt;

  Map<String, dynamic> toJson() => {
    'id': id,
    'dialog_id': dialogId,
    'text': text,
    'model': model,
    'model_label': modelLabel,
    'prompt_version': promptVersion,
    'source_utterance_count': sourceUtteranceCount,
    'completed_at': completedAt.toUtc().toIso8601String(),
  };
}

@immutable
class TranscriptionSession {
  const TranscriptionSession({
    required this.id,
    required this.dialogId,
    required this.kind,
    required this.state,
    required this.createdAt,
  });

  factory TranscriptionSession.fromJson(Map<String, dynamic> json) =>
      TranscriptionSession(
        id: json['id'].toString(),
        dialogId: json['dialog_id'].toString(),
        kind: json['kind']?.toString() ?? 'live',
        state: json['state']?.toString() ?? 'open',
        createdAt: _date(json['created_at']),
      );

  final String id;
  final String dialogId;
  final String kind;
  final String state;
  final DateTime createdAt;
}

@immutable
class PreparedAudioChunk {
  const PreparedAudioChunk({
    required this.id,
    required this.uploadUrl,
    required this.method,
    required this.headers,
  });

  factory PreparedAudioChunk.fromJson(Map<String, dynamic> json) {
    final chunk = Map<String, dynamic>.from(json['chunk'] as Map);
    final rawHeaders = (json['headers'] as Map?) ?? const {};
    return PreparedAudioChunk(
      id: chunk['id'].toString(),
      uploadUrl: json['upload_url'].toString(),
      method: json['method']?.toString() ?? 'PUT',
      headers: rawHeaders.map(
        (key, value) => MapEntry(key.toString(), value.toString()),
      ),
    );
  }

  final String id;
  final String uploadUrl;
  final String method;
  final Map<String, String> headers;
}

class FeatureUnavailableException implements Exception {
  const FeatureUnavailableException([this.message = 'Feature unavailable']);
  final String message;
  @override
  String toString() => message;
}

class RepositoryException implements Exception {
  const RepositoryException(
    this.message, {
    this.code,
    this.requestId,
    this.details = const {},
  });
  final String message;
  final String? code;
  final String? requestId;
  final Map<String, dynamic> details;
  @override
  String toString() => message;
}
