// ignore: unused_import
import 'package:intl/intl.dart' as intl;
import 'app_localizations.dart';

// ignore_for_file: type=lint

/// The translations for English (`en`).
class AppLocalizationsEn extends AppLocalizations {
  AppLocalizationsEn([String locale = 'en']) : super(locale);

  @override
  String get appName => 'Pretty Listener';

  @override
  String get loginTitle => 'Your conversations, clear and useful';

  @override
  String get loginSubtitle =>
      'Record or import audio, then review the transcript, speakers and summary on any device.';

  @override
  String get continueGoogle => 'Continue with Google';

  @override
  String get continueYandex => 'Continue with Yandex';

  @override
  String get continuePrettyListener => 'Continue with Pretty Listener';

  @override
  String get freeForever => 'Free to use. No card required.';

  @override
  String get privacy => 'Privacy';

  @override
  String get terms => 'Terms';

  @override
  String get demoNotice =>
      'Preview mode uses sample conversations and keeps changes on this device.';

  @override
  String get authUnavailable =>
      'Cloud sign-in is not configured for this environment.';

  @override
  String get tryDemo => 'Open preview';

  @override
  String get authProgress => 'Opening secure sign-in…';

  @override
  String get navDialogs => 'Dialogs';

  @override
  String get navRecord => 'Record';

  @override
  String get navImport => 'Import';

  @override
  String get navSpeakers => 'Speakers';

  @override
  String get navSettings => 'Settings';

  @override
  String get dialogsTitle => 'Dialogs';

  @override
  String get dialogsSubtitle => 'Search, continue or revisit any conversation.';

  @override
  String get newDialog => 'New dialog';

  @override
  String get emptyDialogs => 'No dialogs yet';

  @override
  String get emptyDialogsBody =>
      'Start a recording or import an audio file. The transcript will appear here.';

  @override
  String get createFirst => 'Create first dialog';

  @override
  String get searchDialogs => 'Search dialogs';

  @override
  String get untitled => 'Untitled dialog';

  @override
  String get rename => 'Rename';

  @override
  String get delete => 'Delete';

  @override
  String get cancel => 'Cancel';

  @override
  String get save => 'Save';

  @override
  String get create => 'Create';

  @override
  String get dialogTitle => 'Dialog title';

  @override
  String get transcript => 'Transcript';

  @override
  String get speakers => 'Speakers';

  @override
  String get summary => 'Summary';

  @override
  String get export => 'Export';

  @override
  String get searchTranscript => 'Search transcript';

  @override
  String get noTranscript => 'Nothing has been transcribed yet';

  @override
  String get noTranscriptBody =>
      'Record audio in this dialog or wait for the imported file to finish processing.';

  @override
  String get startRecording => 'Start recording';

  @override
  String get live => 'Live';

  @override
  String get processing => 'Processing';

  @override
  String get synced => 'Synced';

  @override
  String get offline => 'Offline';

  @override
  String get recordTitle => 'Record a conversation';

  @override
  String get recordSubtitle =>
      'Audio is captured by this device and processed by the Pretty Listener backend.';

  @override
  String get start => 'Start';

  @override
  String get stop => 'Stop';

  @override
  String get pause => 'Pause';

  @override
  String get resume => 'Resume';

  @override
  String get microphonePermission => 'Microphone access is required to record.';

  @override
  String get recording => 'Recording';

  @override
  String get recordingReady => 'Ready to listen';

  @override
  String get uploading => 'Uploading audio…';

  @override
  String get recordingFinished =>
      'Recording saved. Processing continues in the dialog.';

  @override
  String get importTitle => 'Import audio';

  @override
  String get importSubtitle =>
      'Choose an existing recording and let the backend turn it into a searchable dialog.';

  @override
  String get chooseFile => 'Choose audio file';

  @override
  String get supportedFiles =>
      'WAV, FLAC, MP3, M4A or OGG. Maximum size depends on the server configuration.';

  @override
  String get importing => 'Uploading and preparing transcription…';

  @override
  String get importComplete =>
      'Import accepted. You can follow progress in the dialog.';

  @override
  String get importFailed => 'The file could not be imported.';

  @override
  String get summaryTitle => 'Conversation summary';

  @override
  String get summaryEmpty => 'No summary yet';

  @override
  String get summaryEmptyBody =>
      'Generate a concise recap, decisions and follow-up items from the transcript.';

  @override
  String get generateSummary => 'Generate summary';

  @override
  String get generating => 'Generating…';

  @override
  String get newVersion => 'New version';

  @override
  String get copied => 'Copied';

  @override
  String get exportTitle => 'Take the conversation with you';

  @override
  String get exportBody =>
      'Prepare a clean copy for notes, email or another workspace.';

  @override
  String get plainText => 'Plain text';

  @override
  String get markdown => 'Markdown';

  @override
  String get copy => 'Copy';

  @override
  String get share => 'Share';

  @override
  String get download => 'Download';

  @override
  String get includeTimestamps => 'Include timestamps';

  @override
  String get includeSpeakers => 'Include speaker names';

  @override
  String get exportPreview => 'Preview';

  @override
  String get speakersTitle => 'Speakers';

  @override
  String get speakersSubtitle =>
      'Give recurring voices useful names and keep transcripts easy to scan.';

  @override
  String get newSpeaker => 'New speaker';

  @override
  String get merge => 'Merge';

  @override
  String get renameSpeaker => 'Rename speaker';

  @override
  String get noSpeakers => 'Speakers will appear after transcription.';

  @override
  String get speakerName => 'Speaker name';

  @override
  String get settingsTitle => 'Settings';

  @override
  String get appearance => 'Appearance';

  @override
  String get theme => 'Theme';

  @override
  String get themeSystem => 'System';

  @override
  String get themeLight => 'Light';

  @override
  String get themeDark => 'Dark';

  @override
  String get language => 'Language';

  @override
  String get account => 'Account';

  @override
  String get signedInAs => 'Signed in as';

  @override
  String get logOut => 'Log out';

  @override
  String get backendStatus => 'Connection';

  @override
  String get demoMode => 'Preview data on this device';

  @override
  String get cloudConnected => 'Connected to Pretty Listener Cloud';

  @override
  String get privacyTitle => 'Data and privacy';

  @override
  String get voiceprints => 'Voice recognition';

  @override
  String get voiceprintsBody =>
      'Voiceprints are only created after explicit consent and can be withdrawn in account settings.';

  @override
  String get deviceStorage =>
      'Recent dialogs are cached for reliable access. Authentication tokens use protected storage.';

  @override
  String get about => 'About';

  @override
  String get version => 'Version';

  @override
  String get deleteDialogTitle => 'Delete this dialog?';

  @override
  String get deleteDialogBody =>
      'The dialog and its transcript will be removed from your account. This cannot be undone.';

  @override
  String get errorTitle => 'Something went wrong';

  @override
  String get retry => 'Retry';

  @override
  String get featureUnavailable =>
      'This backend capability is not available yet.';

  @override
  String get saved => 'Saved';

  @override
  String get menu => 'Menu';

  @override
  String get back => 'Back';

  @override
  String get close => 'Close';

  @override
  String get selectLanguage => 'Select language';

  @override
  String get recordingPrivacy =>
      'Make sure everyone knows the conversation is being recorded.';

  @override
  String get sampleMeeting => 'Product sync';

  @override
  String get sampleInterview => 'Research interview';

  @override
  String get sampleNotes => 'Voice notes';

  @override
  String get cloudSupportedFiles => 'WAV or FLAC, up to 25 MiB per file.';

  @override
  String get importTooLarge =>
      'This file exceeds the 25 MiB import limit. Split or compress the audio before importing.';
}
