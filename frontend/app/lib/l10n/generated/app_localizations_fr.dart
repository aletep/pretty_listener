// ignore: unused_import
import 'package:intl/intl.dart' as intl;
import 'app_localizations.dart';

// ignore_for_file: type=lint

/// The translations for French (`fr`).
class AppLocalizationsFr extends AppLocalizations {
  AppLocalizationsFr([String locale = 'fr']) : super(locale);

  @override
  String get appName => 'Pretty Listener';

  @override
  String get loginTitle => 'Vos conversations, claires et utiles';

  @override
  String get loginSubtitle =>
      'Enregistrez ou importez un audio, puis retrouvez transcription, intervenants et résumé sur chaque appareil.';

  @override
  String get continueGoogle => 'Continuer avec Google';

  @override
  String get continueYandex => 'Continuer avec Yandex';

  @override
  String get continuePrettyListener => 'Continuer avec Pretty Listener';

  @override
  String get freeForever => 'Gratuit. Aucune carte requise.';

  @override
  String get privacy => 'Confidentialité';

  @override
  String get terms => 'Conditions';

  @override
  String get demoNotice =>
      'Le mode aperçu utilise des conversations exemples et conserve les modifications sur cet appareil.';

  @override
  String get authUnavailable =>
      'La connexion cloud n’est pas configurée pour cet environnement.';

  @override
  String get tryDemo => 'Ouvrir l’aperçu';

  @override
  String get authProgress => 'Ouverture de la connexion sécurisée…';

  @override
  String get navDialogs => 'Dialogues';

  @override
  String get navRecord => 'Enregistrer';

  @override
  String get navImport => 'Importer';

  @override
  String get navSpeakers => 'Intervenants';

  @override
  String get navSettings => 'Réglages';

  @override
  String get dialogsTitle => 'Dialogues';

  @override
  String get dialogsSubtitle =>
      'Recherchez, poursuivez ou revisitez une conversation.';

  @override
  String get newDialog => 'Nouveau dialogue';

  @override
  String get emptyDialogs => 'Aucun dialogue';

  @override
  String get emptyDialogsBody =>
      'Lancez un enregistrement ou importez un audio. La transcription apparaîtra ici.';

  @override
  String get createFirst => 'Créer le premier dialogue';

  @override
  String get searchDialogs => 'Rechercher des dialogues';

  @override
  String get untitled => 'Dialogue sans titre';

  @override
  String get rename => 'Renommer';

  @override
  String get delete => 'Supprimer';

  @override
  String get cancel => 'Annuler';

  @override
  String get save => 'Enregistrer';

  @override
  String get create => 'Créer';

  @override
  String get dialogTitle => 'Titre du dialogue';

  @override
  String get transcript => 'Transcription';

  @override
  String get speakers => 'Intervenants';

  @override
  String get summary => 'Résumé';

  @override
  String get export => 'Exporter';

  @override
  String get searchTranscript => 'Rechercher dans la transcription';

  @override
  String get noTranscript => 'Aucune transcription pour le moment';

  @override
  String get noTranscriptBody =>
      'Enregistrez dans ce dialogue ou attendez la fin du traitement du fichier importé.';

  @override
  String get startRecording => 'Démarrer l’enregistrement';

  @override
  String get live => 'En direct';

  @override
  String get processing => 'Traitement';

  @override
  String get synced => 'Synchronisé';

  @override
  String get offline => 'Hors ligne';

  @override
  String get recordTitle => 'Enregistrer une conversation';

  @override
  String get recordSubtitle =>
      'Cet appareil capte l’audio, traité ensuite par le backend Pretty Listener.';

  @override
  String get start => 'Démarrer';

  @override
  String get stop => 'Arrêter';

  @override
  String get pause => 'Pause';

  @override
  String get resume => 'Reprendre';

  @override
  String get microphonePermission =>
      'L’accès au microphone est nécessaire pour enregistrer.';

  @override
  String get recording => 'Enregistrement';

  @override
  String get recordingReady => 'Prêt à écouter';

  @override
  String get uploading => 'Envoi de l’audio…';

  @override
  String get recordingFinished =>
      'Enregistrement sauvegardé. Le traitement continue dans le dialogue.';

  @override
  String get importTitle => 'Importer un audio';

  @override
  String get importSubtitle =>
      'Choisissez un enregistrement et laissez le backend créer un dialogue consultable.';

  @override
  String get chooseFile => 'Choisir un fichier audio';

  @override
  String get supportedFiles =>
      'WAV, FLAC, MP3, M4A ou OGG. La taille maximale dépend du serveur.';

  @override
  String get importing => 'Envoi et préparation de la transcription…';

  @override
  String get importComplete =>
      'Import accepté. Suivez sa progression dans le dialogue.';

  @override
  String get importFailed => 'Impossible d’importer le fichier.';

  @override
  String get summaryTitle => 'Résumé de la conversation';

  @override
  String get summaryEmpty => 'Aucun résumé';

  @override
  String get summaryEmptyBody =>
      'Générez une synthèse concise, les décisions et les actions à suivre.';

  @override
  String get generateSummary => 'Générer le résumé';

  @override
  String get generating => 'Génération…';

  @override
  String get newVersion => 'Nouvelle version';

  @override
  String get copied => 'Copié';

  @override
  String get exportTitle => 'Emportez la conversation';

  @override
  String get exportBody =>
      'Préparez une copie nette pour vos notes, un e-mail ou un autre espace.';

  @override
  String get plainText => 'Texte brut';

  @override
  String get markdown => 'Markdown';

  @override
  String get copy => 'Copier';

  @override
  String get share => 'Partager';

  @override
  String get download => 'Télécharger';

  @override
  String get includeTimestamps => 'Inclure les horaires';

  @override
  String get includeSpeakers => 'Inclure les intervenants';

  @override
  String get exportPreview => 'Aperçu';

  @override
  String get speakersTitle => 'Intervenants';

  @override
  String get speakersSubtitle =>
      'Nommez les voix récurrentes pour rendre les transcriptions plus faciles à parcourir.';

  @override
  String get newSpeaker => 'Nouvel intervenant';

  @override
  String get merge => 'Fusionner';

  @override
  String get renameSpeaker => 'Renommer l’intervenant';

  @override
  String get noSpeakers =>
      'Les intervenants apparaîtront après la transcription.';

  @override
  String get speakerName => 'Nom de l’intervenant';

  @override
  String get settingsTitle => 'Réglages';

  @override
  String get appearance => 'Apparence';

  @override
  String get theme => 'Thème';

  @override
  String get themeSystem => 'Système';

  @override
  String get themeLight => 'Clair';

  @override
  String get themeDark => 'Sombre';

  @override
  String get language => 'Langue';

  @override
  String get account => 'Compte';

  @override
  String get signedInAs => 'Connecté en tant que';

  @override
  String get logOut => 'Se déconnecter';

  @override
  String get backendStatus => 'Connexion';

  @override
  String get demoMode => 'Données d’aperçu sur cet appareil';

  @override
  String get cloudConnected => 'Connecté à Pretty Listener Cloud';

  @override
  String get privacyTitle => 'Données et confidentialité';

  @override
  String get voiceprints => 'Reconnaissance vocale';

  @override
  String get voiceprintsBody =>
      'Les empreintes vocales ne sont créées qu’après consentement explicite, révocable dans les réglages du compte.';

  @override
  String get deviceStorage =>
      'Les dialogues récents sont mis en cache. Les jetons de connexion utilisent un stockage protégé.';

  @override
  String get about => 'À propos';

  @override
  String get version => 'Version';

  @override
  String get deleteDialogTitle => 'Supprimer ce dialogue ?';

  @override
  String get deleteDialogBody =>
      'Le dialogue et sa transcription seront supprimés du compte. Cette action est irréversible.';

  @override
  String get errorTitle => 'Un problème est survenu';

  @override
  String get retry => 'Réessayer';

  @override
  String get featureUnavailable =>
      'Cette fonctionnalité backend n’est pas encore disponible.';

  @override
  String get saved => 'Enregistré';

  @override
  String get menu => 'Menu';

  @override
  String get back => 'Retour';

  @override
  String get close => 'Fermer';

  @override
  String get selectLanguage => 'Choisir la langue';

  @override
  String get recordingPrivacy =>
      'Assurez-vous que chaque participant sait que la conversation est enregistrée.';

  @override
  String get sampleMeeting => 'Point produit';

  @override
  String get sampleInterview => 'Entretien de recherche';

  @override
  String get sampleNotes => 'Notes vocales';

  @override
  String get cloudSupportedFiles => 'WAV ou FLAC, jusqu’à 25 Mio par fichier.';

  @override
  String get importTooLarge =>
      'Ce fichier dépasse la limite d’importation de 25 Mio. Divisez ou compressez l’audio avant de l’importer.';
}
