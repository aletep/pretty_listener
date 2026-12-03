import 'dart:async';

import 'package:flutter/foundation.dart';
import 'package:flutter/widgets.dart';
import 'package:flutter_localizations/flutter_localizations.dart';
import 'package:intl/intl.dart' as intl;

import 'app_localizations_de.dart';
import 'app_localizations_en.dart';
import 'app_localizations_es.dart';
import 'app_localizations_fr.dart';
import 'app_localizations_it.dart';
import 'app_localizations_pt.dart';
import 'app_localizations_ru.dart';

// ignore_for_file: type=lint

/// Callers can lookup localized strings with an instance of AppLocalizations
/// returned by `AppLocalizations.of(context)`.
///
/// Applications need to include `AppLocalizations.delegate()` in their app's
/// `localizationDelegates` list, and the locales they support in the app's
/// `supportedLocales` list. For example:
///
/// ```dart
/// import 'generated/app_localizations.dart';
///
/// return MaterialApp(
///   localizationsDelegates: AppLocalizations.localizationsDelegates,
///   supportedLocales: AppLocalizations.supportedLocales,
///   home: MyApplicationHome(),
/// );
/// ```
///
/// ## Update pubspec.yaml
///
/// Please make sure to update your pubspec.yaml to include the following
/// packages:
///
/// ```yaml
/// dependencies:
///   # Internationalization support.
///   flutter_localizations:
///     sdk: flutter
///   intl: any # Use the pinned version from flutter_localizations
///
///   # Rest of dependencies
/// ```
///
/// ## iOS Applications
///
/// iOS applications define key application metadata, including supported
/// locales, in an Info.plist file that is built into the application bundle.
/// To configure the locales supported by your app, you’ll need to edit this
/// file.
///
/// First, open your project’s ios/Runner.xcworkspace Xcode workspace file.
/// Then, in the Project Navigator, open the Info.plist file under the Runner
/// project’s Runner folder.
///
/// Next, select the Information Property List item, select Add Item from the
/// Editor menu, then select Localizations from the pop-up menu.
///
/// Select and expand the newly-created Localizations item then, for each
/// locale your application supports, add a new item and select the locale
/// you wish to add from the pop-up menu in the Value field. This list should
/// be consistent with the languages listed in the AppLocalizations.supportedLocales
/// property.
abstract class AppLocalizations {
  AppLocalizations(String locale)
    : localeName = intl.Intl.canonicalizedLocale(locale.toString());

  final String localeName;

  static AppLocalizations of(BuildContext context) {
    return Localizations.of<AppLocalizations>(context, AppLocalizations)!;
  }

  static const LocalizationsDelegate<AppLocalizations> delegate =
      _AppLocalizationsDelegate();

  /// A list of this localizations delegate along with the default localizations
  /// delegates.
  ///
  /// Returns a list of localizations delegates containing this delegate along with
  /// GlobalMaterialLocalizations.delegate, GlobalCupertinoLocalizations.delegate,
  /// and GlobalWidgetsLocalizations.delegate.
  ///
  /// Additional delegates can be added by appending to this list in
  /// MaterialApp. This list does not have to be used at all if a custom list
  /// of delegates is preferred or required.
  static const List<LocalizationsDelegate<dynamic>> localizationsDelegates =
      <LocalizationsDelegate<dynamic>>[
        delegate,
        GlobalMaterialLocalizations.delegate,
        GlobalCupertinoLocalizations.delegate,
        GlobalWidgetsLocalizations.delegate,
      ];

  /// A list of this localizations delegate's supported locales.
  static const List<Locale> supportedLocales = <Locale>[
    Locale('de'),
    Locale('en'),
    Locale('es'),
    Locale('fr'),
    Locale('it'),
    Locale('pt'),
    Locale('ru'),
  ];

  /// No description provided for @appName.
  ///
  /// In en, this message translates to:
  /// **'Pretty Listener'**
  String get appName;

  /// No description provided for @loginTitle.
  ///
  /// In en, this message translates to:
  /// **'Your conversations, clear and useful'**
  String get loginTitle;

  /// No description provided for @loginSubtitle.
  ///
  /// In en, this message translates to:
  /// **'Record or import audio, then review the transcript, speakers and summary on any device.'**
  String get loginSubtitle;

  /// No description provided for @continueGoogle.
  ///
  /// In en, this message translates to:
  /// **'Continue with Google'**
  String get continueGoogle;

  /// No description provided for @continueYandex.
  ///
  /// In en, this message translates to:
  /// **'Continue with Yandex'**
  String get continueYandex;

  /// No description provided for @continuePrettyListener.
  ///
  /// In en, this message translates to:
  /// **'Continue with Pretty Listener'**
  String get continuePrettyListener;

  /// No description provided for @freeForever.
  ///
  /// In en, this message translates to:
  /// **'Free to use. No card required.'**
  String get freeForever;

  /// No description provided for @privacy.
  ///
  /// In en, this message translates to:
  /// **'Privacy'**
  String get privacy;

  /// No description provided for @terms.
  ///
  /// In en, this message translates to:
  /// **'Terms'**
  String get terms;

  /// No description provided for @demoNotice.
  ///
  /// In en, this message translates to:
  /// **'Preview mode uses sample conversations and keeps changes on this device.'**
  String get demoNotice;

  /// No description provided for @authUnavailable.
  ///
  /// In en, this message translates to:
  /// **'Cloud sign-in is not configured for this environment.'**
  String get authUnavailable;

  /// No description provided for @tryDemo.
  ///
  /// In en, this message translates to:
  /// **'Open preview'**
  String get tryDemo;

  /// No description provided for @authProgress.
  ///
  /// In en, this message translates to:
  /// **'Opening secure sign-in…'**
  String get authProgress;

  /// No description provided for @navDialogs.
  ///
  /// In en, this message translates to:
  /// **'Dialogs'**
  String get navDialogs;

  /// No description provided for @navRecord.
  ///
  /// In en, this message translates to:
  /// **'Record'**
  String get navRecord;

  /// No description provided for @navImport.
  ///
  /// In en, this message translates to:
  /// **'Import'**
  String get navImport;

  /// No description provided for @navSpeakers.
  ///
  /// In en, this message translates to:
  /// **'Speakers'**
  String get navSpeakers;

  /// No description provided for @navSettings.
  ///
  /// In en, this message translates to:
  /// **'Settings'**
  String get navSettings;

  /// No description provided for @dialogsTitle.
  ///
  /// In en, this message translates to:
  /// **'Dialogs'**
  String get dialogsTitle;

  /// No description provided for @dialogsSubtitle.
  ///
  /// In en, this message translates to:
  /// **'Search, continue or revisit any conversation.'**
  String get dialogsSubtitle;

  /// No description provided for @newDialog.
  ///
  /// In en, this message translates to:
  /// **'New dialog'**
  String get newDialog;

  /// No description provided for @emptyDialogs.
  ///
  /// In en, this message translates to:
  /// **'No dialogs yet'**
  String get emptyDialogs;

  /// No description provided for @emptyDialogsBody.
  ///
  /// In en, this message translates to:
  /// **'Start a recording or import an audio file. The transcript will appear here.'**
  String get emptyDialogsBody;

  /// No description provided for @createFirst.
  ///
  /// In en, this message translates to:
  /// **'Create first dialog'**
  String get createFirst;

  /// No description provided for @searchDialogs.
  ///
  /// In en, this message translates to:
  /// **'Search dialogs'**
  String get searchDialogs;

  /// No description provided for @untitled.
  ///
  /// In en, this message translates to:
  /// **'Untitled dialog'**
  String get untitled;

  /// No description provided for @rename.
  ///
  /// In en, this message translates to:
  /// **'Rename'**
  String get rename;

  /// No description provided for @delete.
  ///
  /// In en, this message translates to:
  /// **'Delete'**
  String get delete;

  /// No description provided for @cancel.
  ///
  /// In en, this message translates to:
  /// **'Cancel'**
  String get cancel;

  /// No description provided for @save.
  ///
  /// In en, this message translates to:
  /// **'Save'**
  String get save;

  /// No description provided for @create.
  ///
  /// In en, this message translates to:
  /// **'Create'**
  String get create;

  /// No description provided for @dialogTitle.
  ///
  /// In en, this message translates to:
  /// **'Dialog title'**
  String get dialogTitle;

  /// No description provided for @transcript.
  ///
  /// In en, this message translates to:
  /// **'Transcript'**
  String get transcript;

  /// No description provided for @speakers.
  ///
  /// In en, this message translates to:
  /// **'Speakers'**
  String get speakers;

  /// No description provided for @summary.
  ///
  /// In en, this message translates to:
  /// **'Summary'**
  String get summary;

  /// No description provided for @export.
  ///
  /// In en, this message translates to:
  /// **'Export'**
  String get export;

  /// No description provided for @searchTranscript.
  ///
  /// In en, this message translates to:
  /// **'Search transcript'**
  String get searchTranscript;

  /// No description provided for @noTranscript.
  ///
  /// In en, this message translates to:
  /// **'Nothing has been transcribed yet'**
  String get noTranscript;

  /// No description provided for @noTranscriptBody.
  ///
  /// In en, this message translates to:
  /// **'Record audio in this dialog or wait for the imported file to finish processing.'**
  String get noTranscriptBody;

  /// No description provided for @startRecording.
  ///
  /// In en, this message translates to:
  /// **'Start recording'**
  String get startRecording;

  /// No description provided for @live.
  ///
  /// In en, this message translates to:
  /// **'Live'**
  String get live;

  /// No description provided for @processing.
  ///
  /// In en, this message translates to:
  /// **'Processing'**
  String get processing;

  /// No description provided for @synced.
  ///
  /// In en, this message translates to:
  /// **'Synced'**
  String get synced;

  /// No description provided for @offline.
  ///
  /// In en, this message translates to:
  /// **'Offline'**
  String get offline;

  /// No description provided for @recordTitle.
  ///
  /// In en, this message translates to:
  /// **'Record a conversation'**
  String get recordTitle;

  /// No description provided for @recordSubtitle.
  ///
  /// In en, this message translates to:
  /// **'Audio is captured by this device and processed by the Pretty Listener backend.'**
  String get recordSubtitle;

  /// No description provided for @start.
  ///
  /// In en, this message translates to:
  /// **'Start'**
  String get start;

  /// No description provided for @stop.
  ///
  /// In en, this message translates to:
  /// **'Stop'**
  String get stop;

  /// No description provided for @pause.
  ///
  /// In en, this message translates to:
  /// **'Pause'**
  String get pause;

  /// No description provided for @resume.
  ///
  /// In en, this message translates to:
  /// **'Resume'**
  String get resume;

  /// No description provided for @microphonePermission.
  ///
  /// In en, this message translates to:
  /// **'Microphone access is required to record.'**
  String get microphonePermission;

  /// No description provided for @recording.
  ///
  /// In en, this message translates to:
  /// **'Recording'**
  String get recording;

  /// No description provided for @recordingReady.
  ///
  /// In en, this message translates to:
  /// **'Ready to listen'**
  String get recordingReady;

  /// No description provided for @uploading.
  ///
  /// In en, this message translates to:
  /// **'Uploading audio…'**
  String get uploading;

  /// No description provided for @recordingFinished.
  ///
  /// In en, this message translates to:
  /// **'Recording saved. Processing continues in the dialog.'**
  String get recordingFinished;

  /// No description provided for @importTitle.
  ///
  /// In en, this message translates to:
  /// **'Import audio'**
  String get importTitle;

  /// No description provided for @importSubtitle.
  ///
  /// In en, this message translates to:
  /// **'Choose an existing recording and let the backend turn it into a searchable dialog.'**
  String get importSubtitle;

  /// No description provided for @chooseFile.
  ///
  /// In en, this message translates to:
  /// **'Choose audio file'**
  String get chooseFile;

  /// No description provided for @supportedFiles.
  ///
  /// In en, this message translates to:
  /// **'WAV, FLAC, MP3, M4A or OGG. Maximum size depends on the server configuration.'**
  String get supportedFiles;

  /// No description provided for @importing.
  ///
  /// In en, this message translates to:
  /// **'Uploading and preparing transcription…'**
  String get importing;

  /// No description provided for @importComplete.
  ///
  /// In en, this message translates to:
  /// **'Import accepted. You can follow progress in the dialog.'**
  String get importComplete;

  /// No description provided for @importFailed.
  ///
  /// In en, this message translates to:
  /// **'The file could not be imported.'**
  String get importFailed;

  /// No description provided for @summaryTitle.
  ///
  /// In en, this message translates to:
  /// **'Conversation summary'**
  String get summaryTitle;

  /// No description provided for @summaryEmpty.
  ///
  /// In en, this message translates to:
  /// **'No summary yet'**
  String get summaryEmpty;

  /// No description provided for @summaryEmptyBody.
  ///
  /// In en, this message translates to:
  /// **'Generate a concise recap, decisions and follow-up items from the transcript.'**
  String get summaryEmptyBody;

  /// No description provided for @generateSummary.
  ///
  /// In en, this message translates to:
  /// **'Generate summary'**
  String get generateSummary;

  /// No description provided for @generating.
  ///
  /// In en, this message translates to:
  /// **'Generating…'**
  String get generating;

  /// No description provided for @newVersion.
  ///
  /// In en, this message translates to:
  /// **'New version'**
  String get newVersion;

  /// No description provided for @copied.
  ///
  /// In en, this message translates to:
  /// **'Copied'**
  String get copied;

  /// No description provided for @exportTitle.
  ///
  /// In en, this message translates to:
  /// **'Take the conversation with you'**
  String get exportTitle;

  /// No description provided for @exportBody.
  ///
  /// In en, this message translates to:
  /// **'Prepare a clean copy for notes, email or another workspace.'**
  String get exportBody;

  /// No description provided for @plainText.
  ///
  /// In en, this message translates to:
  /// **'Plain text'**
  String get plainText;

  /// No description provided for @markdown.
  ///
  /// In en, this message translates to:
  /// **'Markdown'**
  String get markdown;

  /// No description provided for @copy.
  ///
  /// In en, this message translates to:
  /// **'Copy'**
  String get copy;

  /// No description provided for @share.
  ///
  /// In en, this message translates to:
  /// **'Share'**
  String get share;

  /// No description provided for @download.
  ///
  /// In en, this message translates to:
  /// **'Download'**
  String get download;

  /// No description provided for @includeTimestamps.
  ///
  /// In en, this message translates to:
  /// **'Include timestamps'**
  String get includeTimestamps;

  /// No description provided for @includeSpeakers.
  ///
  /// In en, this message translates to:
  /// **'Include speaker names'**
  String get includeSpeakers;

  /// No description provided for @exportPreview.
  ///
  /// In en, this message translates to:
  /// **'Preview'**
  String get exportPreview;

  /// No description provided for @speakersTitle.
  ///
  /// In en, this message translates to:
  /// **'Speakers'**
  String get speakersTitle;

  /// No description provided for @speakersSubtitle.
  ///
  /// In en, this message translates to:
  /// **'Give recurring voices useful names and keep transcripts easy to scan.'**
  String get speakersSubtitle;

  /// No description provided for @newSpeaker.
  ///
  /// In en, this message translates to:
  /// **'New speaker'**
  String get newSpeaker;

  /// No description provided for @merge.
  ///
  /// In en, this message translates to:
  /// **'Merge'**
  String get merge;

  /// No description provided for @renameSpeaker.
  ///
  /// In en, this message translates to:
  /// **'Rename speaker'**
  String get renameSpeaker;

  /// No description provided for @noSpeakers.
  ///
  /// In en, this message translates to:
  /// **'Speakers will appear after transcription.'**
  String get noSpeakers;

  /// No description provided for @speakerName.
  ///
  /// In en, this message translates to:
  /// **'Speaker name'**
  String get speakerName;

  /// No description provided for @settingsTitle.
  ///
  /// In en, this message translates to:
  /// **'Settings'**
  String get settingsTitle;

  /// No description provided for @appearance.
  ///
  /// In en, this message translates to:
  /// **'Appearance'**
  String get appearance;

  /// No description provided for @theme.
  ///
  /// In en, this message translates to:
  /// **'Theme'**
  String get theme;

  /// No description provided for @themeSystem.
  ///
  /// In en, this message translates to:
  /// **'System'**
  String get themeSystem;

  /// No description provided for @themeLight.
  ///
  /// In en, this message translates to:
  /// **'Light'**
  String get themeLight;

  /// No description provided for @themeDark.
  ///
  /// In en, this message translates to:
  /// **'Dark'**
  String get themeDark;

  /// No description provided for @language.
  ///
  /// In en, this message translates to:
  /// **'Language'**
  String get language;

  /// No description provided for @account.
  ///
  /// In en, this message translates to:
  /// **'Account'**
  String get account;

  /// No description provided for @signedInAs.
  ///
  /// In en, this message translates to:
  /// **'Signed in as'**
  String get signedInAs;

  /// No description provided for @logOut.
  ///
  /// In en, this message translates to:
  /// **'Log out'**
  String get logOut;

  /// No description provided for @backendStatus.
  ///
  /// In en, this message translates to:
  /// **'Connection'**
  String get backendStatus;

  /// No description provided for @demoMode.
  ///
  /// In en, this message translates to:
  /// **'Preview data on this device'**
  String get demoMode;

  /// No description provided for @cloudConnected.
  ///
  /// In en, this message translates to:
  /// **'Connected to Pretty Listener Cloud'**
  String get cloudConnected;

  /// No description provided for @privacyTitle.
  ///
  /// In en, this message translates to:
  /// **'Data and privacy'**
  String get privacyTitle;

  /// No description provided for @voiceprints.
  ///
  /// In en, this message translates to:
  /// **'Voice recognition'**
  String get voiceprints;

  /// No description provided for @voiceprintsBody.
  ///
  /// In en, this message translates to:
  /// **'Voiceprints are only created after explicit consent and can be withdrawn in account settings.'**
  String get voiceprintsBody;

  /// No description provided for @deviceStorage.
  ///
  /// In en, this message translates to:
  /// **'Recent dialogs are cached for reliable access. Authentication tokens use protected storage.'**
  String get deviceStorage;

  /// No description provided for @about.
  ///
  /// In en, this message translates to:
  /// **'About'**
  String get about;

  /// No description provided for @version.
  ///
  /// In en, this message translates to:
  /// **'Version'**
  String get version;

  /// No description provided for @deleteDialogTitle.
  ///
  /// In en, this message translates to:
  /// **'Delete this dialog?'**
  String get deleteDialogTitle;

  /// No description provided for @deleteDialogBody.
  ///
  /// In en, this message translates to:
  /// **'The dialog and its transcript will be removed from your account. This cannot be undone.'**
  String get deleteDialogBody;

  /// No description provided for @errorTitle.
  ///
  /// In en, this message translates to:
  /// **'Something went wrong'**
  String get errorTitle;

  /// No description provided for @retry.
  ///
  /// In en, this message translates to:
  /// **'Retry'**
  String get retry;

  /// No description provided for @featureUnavailable.
  ///
  /// In en, this message translates to:
  /// **'This backend capability is not available yet.'**
  String get featureUnavailable;

  /// No description provided for @saved.
  ///
  /// In en, this message translates to:
  /// **'Saved'**
  String get saved;

  /// No description provided for @menu.
  ///
  /// In en, this message translates to:
  /// **'Menu'**
  String get menu;

  /// No description provided for @back.
  ///
  /// In en, this message translates to:
  /// **'Back'**
  String get back;

  /// No description provided for @close.
  ///
  /// In en, this message translates to:
  /// **'Close'**
  String get close;

  /// No description provided for @selectLanguage.
  ///
  /// In en, this message translates to:
  /// **'Select language'**
  String get selectLanguage;

  /// No description provided for @recordingPrivacy.
  ///
  /// In en, this message translates to:
  /// **'Make sure everyone knows the conversation is being recorded.'**
  String get recordingPrivacy;

  /// No description provided for @sampleMeeting.
  ///
  /// In en, this message translates to:
  /// **'Product sync'**
  String get sampleMeeting;

  /// No description provided for @sampleInterview.
  ///
  /// In en, this message translates to:
  /// **'Research interview'**
  String get sampleInterview;

  /// No description provided for @sampleNotes.
  ///
  /// In en, this message translates to:
  /// **'Voice notes'**
  String get sampleNotes;

  /// No description provided for @cloudSupportedFiles.
  ///
  /// In en, this message translates to:
  /// **'WAV or FLAC, up to 25 MiB per file.'**
  String get cloudSupportedFiles;

  /// No description provided for @importTooLarge.
  ///
  /// In en, this message translates to:
  /// **'This file exceeds the 25 MiB import limit. Split or compress the audio before importing.'**
  String get importTooLarge;
}

class _AppLocalizationsDelegate
    extends LocalizationsDelegate<AppLocalizations> {
  const _AppLocalizationsDelegate();

  @override
  Future<AppLocalizations> load(Locale locale) {
    return SynchronousFuture<AppLocalizations>(lookupAppLocalizations(locale));
  }

  @override
  bool isSupported(Locale locale) => <String>[
    'de',
    'en',
    'es',
    'fr',
    'it',
    'pt',
    'ru',
  ].contains(locale.languageCode);

  @override
  bool shouldReload(_AppLocalizationsDelegate old) => false;
}

AppLocalizations lookupAppLocalizations(Locale locale) {
  // Lookup logic when only language code is specified.
  switch (locale.languageCode) {
    case 'de':
      return AppLocalizationsDe();
    case 'en':
      return AppLocalizationsEn();
    case 'es':
      return AppLocalizationsEs();
    case 'fr':
      return AppLocalizationsFr();
    case 'it':
      return AppLocalizationsIt();
    case 'pt':
      return AppLocalizationsPt();
    case 'ru':
      return AppLocalizationsRu();
  }

  throw FlutterError(
    'AppLocalizations.delegate failed to load unsupported locale "$locale". This is likely '
    'an issue with the localizations generation tool. Please file an issue '
    'on GitHub with a reproducible sample app and the gen-l10n configuration '
    'that was used.',
  );
}
