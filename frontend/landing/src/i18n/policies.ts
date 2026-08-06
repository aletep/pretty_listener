import type { Locale } from './content';

export type PolicyKind = 'privacy' | 'terms' | 'voiceprints';
type PolicySection = { title: string; text: string };
type Policy = { title: string; intro: string; sections: PolicySection[] };
type PolicyBundle = {
  back: string;
  updated: string;
  notice: string;
  privacy: Policy;
  terms: Policy;
  voiceprints: Policy;
};

export const policies: Record<Locale, PolicyBundle> = {
  en: {
    back: 'Back to Pretty Listener',
    updated: 'Product policy overview · August 2026',
    notice: 'This overview describes the intended product behavior. Final legal terms must be approved before production release.',
    privacy: {
      title: 'Privacy overview',
      intro: 'Pretty Listener is designed to make cloud processing visible and understandable.',
      sections: [
        { title: 'Cloud processing', text: 'Web and mobile audio is sent to the Pretty Listener backend for transcription and summary generation. Recording starts only after your action and platform permission.' },
        { title: 'Temporary raw audio', text: 'Raw audio is kept only as long as the published retention policy requires for processing, retries, and cleanup. Transcripts and summaries remain in your account until you delete them.' },
        { title: 'Account and device data', text: 'The service stores the minimum account, device, synchronization, and usage information required to provide the product. Transcript content is excluded from product analytics.' },
        { title: 'Your controls', text: 'You can revoke devices, clear local data, withdraw voiceprint consent, and delete dialogs. Account deletion will be available when the production backend contract is enabled.' },
      ],
    },
    terms: {
      title: 'Terms overview',
      intro: 'Use Pretty Listener responsibly and only for conversations you are allowed to record and process.',
      sections: [
        { title: 'Recording responsibility', text: 'You are responsible for following applicable recording laws, obtaining required permission, and informing participants where required.' },
        { title: 'Accuracy', text: 'Transcripts and AI-generated summaries can contain mistakes. Review important names, decisions, obligations, and sensitive statements before relying on them.' },
        { title: 'Free access and limits', text: 'The first release provides a free entitlement with usage limits shown in the application. Free access does not mean unlimited processing or guaranteed availability.' },
        { title: 'Acceptable use', text: 'Do not use the service to violate rights, bypass access controls, upload unlawful material, or attempt to disrupt the platform.' },
      ],
    },
    voiceprints: {
      title: 'Voiceprint consent overview',
      intro: 'Voiceprints help keep speaker labels consistent. They are separate from transcription and require explicit consent.',
      sections: [
        { title: 'What is stored', text: 'A voiceprint is a numerical representation used to compare speech segments. It is not raw audio and should not be presented as reliable biometric identification.' },
        { title: 'Separate consent', text: 'Voiceprint processing remains disabled until you explicitly accept the current versioned policy. General terms do not silently enable it.' },
        { title: 'Withdrawal', text: 'You can withdraw consent in Privacy settings. The backend removes stored voiceprint vectors according to policy; transcript text is not deleted unless you delete it separately.' },
      ],
    },
  },
  ru: {
    back: 'Вернуться к Pretty Listener',
    updated: 'Обзор продуктовой политики · август 2026',
    notice: 'Этот обзор описывает планируемое поведение продукта. Итоговые юридические документы должны быть утверждены до production-релиза.',
    privacy: {
      title: 'Обзор приватности',
      intro: 'Pretty Listener делает облачную обработку заметной и понятной пользователю.',
      sections: [
        { title: 'Облачная обработка', text: 'Audio web и mobile версий отправляется backend Pretty Listener для распознавания и подготовки итогов. Запись начинается только после вашего действия и системного разрешения.' },
        { title: 'Временное исходное аудио', text: 'Исходное audio хранится только на срок, который требуется опубликованной политикой для обработки, повторов и удаления. Расшифровки и итоги остаются в аккаунте до удаления пользователем.' },
        { title: 'Данные аккаунта и устройств', text: 'Сервис хранит минимальные данные аккаунта, устройств, синхронизации и использования, необходимые для работы. Содержимое расшифровок исключено из продуктовой аналитики.' },
        { title: 'Ваши настройки', text: 'Можно отозвать устройство, очистить локальные данные, отозвать согласие на voiceprints и удалить диалоги. Удаление аккаунта появится после включения production backend-контракта.' },
      ],
    },
    terms: {
      title: 'Обзор условий использования',
      intro: 'Используйте Pretty Listener ответственно и только для разговоров, которые вы вправе записывать и обрабатывать.',
      sections: [
        { title: 'Ответственность за запись', text: 'Вы отвечаете за соблюдение применимых законов, получение необходимых разрешений и уведомление участников там, где это требуется.' },
        { title: 'Точность', text: 'Расшифровки и AI-итоги могут содержать ошибки. Проверяйте важные имена, решения, обязательства и чувствительные формулировки.' },
        { title: 'Бесплатный доступ и лимиты', text: 'Первая версия предоставляет бесплатный доступ с лимитами, показанными в приложении. Бесплатность не означает безлимитную обработку или гарантированную доступность.' },
        { title: 'Допустимое использование', text: 'Нельзя нарушать чужие права, обходить ограничения доступа, загружать незаконные материалы или пытаться нарушить работу платформы.' },
      ],
    },
    voiceprints: {
      title: 'Обзор согласия на voiceprints',
      intro: 'Voiceprints помогают сохранять постоянные метки собеседников. Они отделены от расшифровки и требуют явного согласия.',
      sections: [
        { title: 'Что хранится', text: 'Voiceprint — числовое представление для сравнения речевых фрагментов. Это не исходное аудио и не надежная биометрическая идентификация.' },
        { title: 'Отдельное согласие', text: 'Обработка voiceprints выключена, пока вы явно не примете текущую версию политики. Общие условия не включают ее автоматически.' },
        { title: 'Отзыв', text: 'Согласие можно отозвать в настройках приватности. Backend удалит сохраненные vectors по политике; текст расшифровки удаляется только отдельно.' },
      ],
    },
  },
  de: {
    back: 'Zurück zu Pretty Listener', updated: 'Produktübersicht · August 2026', notice: 'Diese Übersicht beschreibt das geplante Produktverhalten. Finale Rechtstexte werden vor dem Produktionsstart geprüft.',
    privacy: { title: 'Datenschutzübersicht', intro: 'Pretty Listener macht Cloud-Verarbeitung sichtbar und verständlich.', sections: [
      { title: 'Cloud-Verarbeitung', text: 'Web- und Mobile-Audio wird zur Transkription und Zusammenfassung an das Pretty Listener Backend gesendet. Die Aufnahme startet nur nach Ihrer Aktion und Freigabe.' },
      { title: 'Temporäres Roh-Audio', text: 'Roh-Audio bleibt nur so lange wie für Verarbeitung, Wiederholungen und Löschung laut veröffentlichter Richtlinie nötig.' },
      { title: 'Konto- und Gerätedaten', text: 'Gespeichert werden nur erforderliche Konto-, Geräte-, Synchronisations- und Nutzungsdaten. Transkriptinhalte sind von Produktanalysen ausgeschlossen.' },
      { title: 'Ihre Kontrolle', text: 'Sie können Geräte widerrufen, lokale Daten löschen, Voiceprint-Einwilligung zurückziehen und Dialoge löschen.' },
    ] },
    terms: { title: 'Nutzungsübersicht', intro: 'Verwenden Sie Pretty Listener nur für Gespräche, die Sie aufnehmen und verarbeiten dürfen.', sections: [
      { title: 'Verantwortung', text: 'Sie sind für geltende Gesetze, erforderliche Einwilligungen und Hinweise an Teilnehmer verantwortlich.' },
      { title: 'Genauigkeit', text: 'Transkripte und KI-Zusammenfassungen können Fehler enthalten. Prüfen Sie wichtige Aussagen.' },
      { title: 'Kostenlos und begrenzt', text: 'Die erste Version bietet kostenlosen Zugang mit in der App sichtbaren Nutzungslimits.' },
      { title: 'Zulässige Nutzung', text: 'Rechteverletzungen, Umgehung von Zugriffsschutz und Störung der Plattform sind untersagt.' },
    ] },
    voiceprints: { title: 'Voiceprint-Einwilligung', intro: 'Voiceprints helfen bei konsistenten Sprecherlabels und benötigen eine separate Einwilligung.', sections: [
      { title: 'Gespeicherte Daten', text: 'Ein Voiceprint ist eine numerische Darstellung zum Vergleich von Sprachsegmenten, kein Roh-Audio und keine verlässliche Identifikation.' },
      { title: 'Separate Einwilligung', text: 'Die Funktion bleibt aus, bis Sie die aktuelle Richtlinie ausdrücklich akzeptieren.' },
      { title: 'Widerruf', text: 'Sie können die Einwilligung widerrufen. Vektoren werden entfernt; Transkripttext wird nur separat gelöscht.' },
    ] },
  },
  fr: {
    back: 'Retour à Pretty Listener', updated: 'Aperçu produit · août 2026', notice: 'Cet aperçu décrit le comportement prévu. Les textes juridiques définitifs seront validés avant la production.',
    privacy: { title: 'Aperçu de confidentialité', intro: 'Pretty Listener rend le traitement cloud visible et compréhensible.', sections: [
      { title: 'Traitement cloud', text: 'L’audio web et mobile est envoyé au backend Pretty Listener pour transcription et résumé, uniquement après votre action et autorisation.' },
      { title: 'Audio brut temporaire', text: 'L’audio brut reste uniquement le temps nécessaire au traitement, aux nouvelles tentatives et à la suppression selon la politique publiée.' },
      { title: 'Compte et appareils', text: 'Seules les données nécessaires au compte, aux appareils, à la synchronisation et à l’usage sont conservées. Le contenu est exclu des analyses produit.' },
      { title: 'Vos contrôles', text: 'Vous pouvez révoquer des appareils, effacer les données locales, retirer le consentement voiceprint et supprimer les dialogues.' },
    ] },
    terms: { title: 'Aperçu des conditions', intro: 'Utilisez Pretty Listener uniquement pour les conversations que vous êtes autorisé à enregistrer.', sections: [
      { title: 'Responsabilité', text: 'Vous devez respecter les lois, obtenir les autorisations et informer les participants lorsque nécessaire.' },
      { title: 'Exactitude', text: 'Les transcriptions et résumés IA peuvent contenir des erreurs. Vérifiez les éléments importants.' },
      { title: 'Accès gratuit et limites', text: 'La première version offre un accès gratuit avec des limites visibles dans l’application.' },
      { title: 'Utilisation acceptable', text: 'Il est interdit de violer des droits, contourner les accès ou perturber la plateforme.' },
    ] },
    voiceprints: { title: 'Consentement voiceprint', intro: 'Les voiceprints aident à garder des étiquettes cohérentes et exigent un consentement séparé.', sections: [
      { title: 'Données conservées', text: 'Un voiceprint est une représentation numérique de comparaison, pas l’audio brut ni une identification fiable.' },
      { title: 'Consentement séparé', text: 'La fonction reste désactivée jusqu’à l’acceptation explicite de la politique en vigueur.' },
      { title: 'Retrait', text: 'Vous pouvez retirer votre consentement. Les vecteurs sont supprimés; le texte se supprime séparément.' },
    ] },
  },
  it: {
    back: 'Torna a Pretty Listener', updated: 'Panoramica prodotto · agosto 2026', notice: 'Questa panoramica descrive il comportamento previsto. I testi legali finali saranno approvati prima della produzione.',
    privacy: { title: 'Panoramica privacy', intro: 'Pretty Listener rende visibile e comprensibile l’elaborazione cloud.', sections: [
      { title: 'Elaborazione cloud', text: 'L’audio web e mobile viene inviato al backend Pretty Listener per trascrizione e riepilogo solo dopo la tua azione e autorizzazione.' },
      { title: 'Audio grezzo temporaneo', text: 'L’audio resta solo per il tempo necessario a elaborazione, tentativi e rimozione secondo la policy pubblicata.' },
      { title: 'Account e dispositivi', text: 'Conserviamo solo dati necessari per account, dispositivi, sincronizzazione e utilizzo. Il contenuto è escluso dalle analisi prodotto.' },
      { title: 'I tuoi controlli', text: 'Puoi revocare dispositivi, cancellare dati locali, ritirare il consenso voiceprint ed eliminare dialoghi.' },
    ] },
    terms: { title: 'Panoramica termini', intro: 'Usa Pretty Listener solo per conversazioni che puoi registrare e trattare.', sections: [
      { title: 'Responsabilità', text: 'Devi rispettare le leggi, ottenere permessi e informare i partecipanti quando richiesto.' },
      { title: 'Accuratezza', text: 'Trascrizioni e riepiloghi IA possono contenere errori. Verifica le informazioni importanti.' },
      { title: 'Accesso gratuito e limiti', text: 'La prima versione offre accesso gratuito con limiti visibili nell’app.' },
      { title: 'Uso accettabile', text: 'Non violare diritti, aggirare accessi o tentare di interrompere la piattaforma.' },
    ] },
    voiceprints: { title: 'Consenso voiceprint', intro: 'I voiceprint aiutano a mantenere coerenti i parlanti e richiedono consenso separato.', sections: [
      { title: 'Dati memorizzati', text: 'Un voiceprint è una rappresentazione numerica per confrontare la voce, non audio grezzo né identificazione certa.' },
      { title: 'Consenso separato', text: 'La funzione resta disattivata finché non accetti esplicitamente la policy corrente.' },
      { title: 'Revoca', text: 'Puoi revocare il consenso. I vettori vengono rimossi; il testo si elimina separatamente.' },
    ] },
  },
  es: {
    back: 'Volver a Pretty Listener', updated: 'Resumen del producto · agosto de 2026', notice: 'Este resumen describe el comportamiento previsto. Los textos legales finales se aprobarán antes de producción.',
    privacy: { title: 'Resumen de privacidad', intro: 'Pretty Listener hace visible y comprensible el procesamiento en la nube.', sections: [
      { title: 'Procesamiento en la nube', text: 'El audio web y móvil se envía al backend Pretty Listener para transcripción y resumen solo tras tu acción y permiso.' },
      { title: 'Audio original temporal', text: 'El audio solo permanece lo necesario para procesar, reintentar y eliminar según la política publicada.' },
      { title: 'Cuenta y dispositivos', text: 'Se guardan los datos mínimos de cuenta, dispositivos, sincronización y uso. El contenido no entra en analítica de producto.' },
      { title: 'Tus controles', text: 'Puedes revocar dispositivos, borrar datos locales, retirar el consentimiento voiceprint y eliminar diálogos.' },
    ] },
    terms: { title: 'Resumen de términos', intro: 'Usa Pretty Listener solo con conversaciones que puedes grabar y procesar.', sections: [
      { title: 'Responsabilidad', text: 'Debes cumplir las leyes, obtener permisos y avisar a los participantes cuando corresponda.' },
      { title: 'Precisión', text: 'Las transcripciones y resúmenes de IA pueden contener errores. Revisa la información importante.' },
      { title: 'Acceso gratuito y límites', text: 'La primera versión ofrece acceso gratuito con límites visibles en la aplicación.' },
      { title: 'Uso aceptable', text: 'No violes derechos, evites controles de acceso ni intentes interrumpir la plataforma.' },
    ] },
    voiceprints: { title: 'Consentimiento voiceprint', intro: 'Los voiceprints mantienen etiquetas coherentes y requieren consentimiento separado.', sections: [
      { title: 'Datos almacenados', text: 'Un voiceprint es una representación numérica para comparar voz, no audio original ni identificación fiable.' },
      { title: 'Consentimiento separado', text: 'La función sigue desactivada hasta aceptar expresamente la política actual.' },
      { title: 'Retirada', text: 'Puedes retirar el consentimiento. Los vectores se eliminan; el texto se borra por separado.' },
    ] },
  },
  pt: {
    back: 'Voltar ao Pretty Listener', updated: 'Visão geral do produto · agosto de 2026', notice: 'Esta visão descreve o comportamento planejado. Os textos legais finais serão aprovados antes da produção.',
    privacy: { title: 'Visão geral de privacidade', intro: 'Pretty Listener torna o processamento em nuvem visível e compreensível.', sections: [
      { title: 'Processamento em nuvem', text: 'O áudio web e mobile é enviado ao backend Pretty Listener para transcrição e resumo apenas após sua ação e permissão.' },
      { title: 'Áudio bruto temporário', text: 'O áudio fica somente pelo tempo necessário para processar, tentar novamente e remover conforme a política publicada.' },
      { title: 'Conta e dispositivos', text: 'Guardamos apenas dados necessários de conta, dispositivos, sincronização e uso. O conteúdo não entra na análise do produto.' },
      { title: 'Seus controles', text: 'Você pode revogar dispositivos, limpar dados locais, retirar consentimento voiceprint e excluir diálogos.' },
    ] },
    terms: { title: 'Visão geral dos termos', intro: 'Use Pretty Listener somente em conversas que você pode gravar e processar.', sections: [
      { title: 'Responsabilidade', text: 'Você deve cumprir leis, obter permissões e informar participantes quando necessário.' },
      { title: 'Precisão', text: 'Transcrições e resumos de IA podem conter erros. Revise informações importantes.' },
      { title: 'Acesso gratuito e limites', text: 'A primeira versão oferece acesso gratuito com limites visíveis no aplicativo.' },
      { title: 'Uso aceitável', text: 'Não viole direitos, contorne acesso ou tente interromper a plataforma.' },
    ] },
    voiceprints: { title: 'Consentimento voiceprint', intro: 'Voiceprints ajudam a manter falantes consistentes e exigem consentimento separado.', sections: [
      { title: 'Dados armazenados', text: 'Um voiceprint é uma representação numérica para comparar voz, não áudio bruto nem identificação confiável.' },
      { title: 'Consentimento separado', text: 'O recurso fica desligado até você aceitar explicitamente a política atual.' },
      { title: 'Retirada', text: 'Você pode retirar o consentimento. Vetores são removidos; o texto é excluído separadamente.' },
    ] },
  },
};
