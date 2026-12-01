# Collaudo Netatmo Enhanced 1.0.0-rc.2

Procedura per Smarther BNS su Home Assistant Core 2026.11.3. Fai un backup e installa `v1.0.0-rc.2` dal Marketplace abilitando **Pre-release** quando la versione è pubblicata. Riavvia mantenendo voce e credenziali esistenti. Verifica entità, storico, modalità webhook e icona. In italiano il preset climate deve mostrare **Programma**. Il valore per le automazioni rimane `schedule`. L’etichetta inglese resta **Schedule**. [Installazione delle pre-release](https://contributors.home-assistant.io/marketplace/guides/releases/).

Su Core 2026.11.3, Chromium in cloud ha mostrato **Programma** per intero e risolto le icone di Programma e Antigelo fra 320 e 1280 pixel CSS. Le larghezze mobili sono state emulate. Se dopo l’aggiornamento vedi ancora la dicitura o il pallino precedente, conferma la versione caricata e il riavvio di Home Assistant, poi riapri app o browser. In una prova isolata, un browser nuovo ha ricevuto ancora la vecchia traduzione mentre Core era in esecuzione con la traduzione già caricata. Verifica anche su iPhone.

## Ritorno a Programma

Inizia in riscaldamento e annota la modalità della casa e quella della stanza. Esegui un caso alla volta, poi ripristina la configurazione iniziale. Ripeti anche la prova con lo stesso percorso vocale che ha prodotto il problema in RC1. [Procedura Alexa](compatibilita-alexa.md).

| Caso | Dopo aver scelto **Programma** o **Auto** |
|---|---|
| Casa in Programmazione e stanza in Antigelo, dopo il comando vocale osservato | Un `setstate` locale ripristina `home` e la stanza torna alla programmazione. Verifica che la casa resti in Programmazione. |
| Antigelo globale e stanza che segue la casa | `setthermmode` ripristina il programma globale. Conferma da app e Home Assistant. |
| Antigelo di casa e stanza | Verifica prima il ritorno globale. La scrittura locale è ammessa solo se rimane lo stesso Antigelo nella stanza. Controlla che altre modifiche sopraggiunte restino valide. |
| Stato incompleto | Dopo un webhook privo della modalità di casa, verifica la lettura API di riconciliazione. Se lo stato resta incerto, controlla il messaggio in Home Assistant e lo stato del termostato prima di riprovare. |

1. Dopo aver verificato il ritorno con **Programma**, usa lo stesso spegnimento Alexa prima di ciascuna prova separata. Imposta un setpoint dal climate, imposta un override con `netatmo_enhanced.set_manual_temperature`, poi avvia un Boost da 30 minuti. Verifica stato e scadenza in Home + Control. Ripristina la programmazione o interrompi Boost al termine di ogni prova.
2. Riproduci una volta da Alexa il passaggio Antigelo → Programmazione → Manuale con una richiesta di temperatura. Confronta la successione dei webhook e controlla che Home Assistant presenti il setpoint e la scadenza finali.
3. Esegui un breve controllo estivo. Cambia stagione da Home + Control seguendo la procedura delle valvole e prova **Spento → Auto** con la casa in Programmazione. I casi di stato incompleto o risposte obsolete hanno copertura automatica. [Regressioni RC1](collaudo-1.0.0-rc.1.md#comandi-e-recupero).

## Cronologia comandi

1. Scarica la diagnostica ed esamina `command_history.current_session`. Cerca `before`, `selected_endpoints`, `writes`, `intermediate`, `after` e `result`. `confirmation` indica la prova push o API. Per esempio, un HTTP 200 con verifiche che mostrano ancora lo stato precedente può avere esito `accepted_no_effect_observed`.
2. Nelle opzioni della voce attiva **Conserva lo storico diagnostico dei comandi**, esegui un comando reversibile e ricarica la voce. Scarica un nuovo export e confronta `previous_sessions` con la nuova `current_session`. Ripeti la verifica dopo il prossimo riavvio. Il limite complessivo è 100 comandi delle ultime 48 ore. L’opzione parte disattivata e salva anche i record ancora in memoria. Le scritture vengono raggruppate e lo storico scaduto viene escluso dall’export e rimosso al successivo salvataggio.
3. Esegui `netatmo_enhanced.clear_command_history` in **Strumenti per sviluppatori → Azioni** come amministratore. L’azione opera sulle voci Enhanced caricate e non richiede una destinazione. Verifica i due elenchi vuoti, poi disattiva la conservazione se era solo una prova. La disattivazione rimuove l’archivio locale e lascia in memoria la sessione corrente. Conserva gli export completi in locale, poiché possono contenere orari e parametri dei comandi.

## Misure e riscontri

- Annota modo di casa e stanza, comando, conferma e differenze delle righe `netatmo_api.http_requests` per origine ed endpoint. Usa `receipt_to_publication_ms` per la latenza interna, e misura a parte il tempo dall’azione al dispositivo. Usa `cloud_push.started_at_utc` e `uptime_seconds` per distinguere le sessioni. Conserva gli export completi in locale.
- Nella sessione RC1 documentata, la diagnostica cumulativa conta 30 consegne autenticate, 28 aggiornamenti diretti e 29 tentativi HTTP riusciti. I 25 campioni di sola pubblicazione push hanno avuto mediana 4,328 ms e massimo 5,367 ms. Una prova di ritorno ha mostrato una scrittura `setthermmode` HTTP 200 e un comando rimasto senza conferma.
- Lascia attivo il polling di 10 minuti e verifica un ciclo durante Cloud Push. Dopo la migrazione, prova webhook, un comando e polling con la voce ufficiale disattivata. Ripeti dopo un riavvio e, se cade nella finestra di prova, dopo il rinnovo OAuth ordinario. La validazione RC2 sul dispositivo è distinta dai risultati RC1. [Disabilitazione reversibile](migrazione-netatmo-ufficiale.md#disabilitare-e-ripristinare).

### Benchmark offline Cloud Push

Cinque serie alternate di 100 webhook firmati per versione. Home Assistant Core 2026.11.3, Python 3.14.10 e simulatore Netatmo nello stesso ambiente cloud. Le colonne mediana e p95 riportano le mediane delle cinque serie. Il massimo comprende tutte le serie.

| Versione | Mediana | p95 | Massimo | Richieste HTTP ogni 100 webhook |
|---|---:|---:|---:|---:|
| `1.0.0-rc.1` | 0,117 ms | 0,315 ms | 0,724 ms | 0 |
| `1.0.0-rc.2` | 0,119 ms | 0,277 ms | 1,545 ms | 0 |

Per ripetere una serie nella radice di ciascuna versione, con Core installato nell’ambiente Python.

```sh
PYTHONPATH=tests python -m unittest -q test_push_runtime.PushRuntimeTests.test_complete_push_batch_does_not_read_api_and_meets_offline_latency
```

## Rollback

Se hai attivato la conservazione della cronologia, disattivala nella RC2 prima del rollback per rimuovere l’archivio locale. Scegli `v1.0.0-rc.1` nel menu delle versioni Marketplace e riavvia mantenendo la voce. Puoi tornare a `v0.6.0` con la stessa procedura. Se stavi migrando dalla voce ufficiale, riabilita le integrazioni e ripristina i riferimenti secondo l’inventario. [Migrazione e ripristino](migrazione-netatmo-ufficiale.md#disabilitare-e-ripristinare).

Dopo revisione e CI verde il manutentore può preparare `v1.0.0-rc.2` come pre-release GitHub. Prima della stabile raccogli il riscontro sul ritorno dalla stanza e dalla casa, la prova Alexa, la gestione della cronologia, il riavvio, il rinnovo OAuth e il rollback. [Note RC2](release-notes-1.0.0-rc.2.md).
