# Collaudo Netatmo Enhanced 0.6.0

Procedura per BTicino Smarther BNS su Raspberry Pi 4 ARM64, Home Assistant OS 18.5 e Core 2026.11.3. Esegui le prove sul termostato una alla volta e ripristina i valori iniziali al termine.

## Installazione

1. Fai un backup di Home Assistant. Quando la pre-release è disponibile, abilita **Pre-release** nella scheda Netatmo Enhanced in **Impostazioni → Marketplace**, aggiorna le informazioni del repository e installa la 0.6.0. Riavvia mantenendo la voce configurata. [Aggiornamenti Marketplace](https://contributors.home-assistant.io/marketplace/guides/releases/).
2. Verifica l’icona nella scheda, ID delle entità, storico, credenziali, modalità webhook e registrazione. Tieni attivo il polling nella fase di collaudo. In Cloud Push, salva una diagnostica iniziale prima di cambiare qualcosa.

## Prove e misure

| Prova | Cosa verificare |
|---|---|
| Comandi ordinari | Cambia il setpoint da app, display e Home Assistant. Verifica Programmazione, Assente e Antigelo in riscaldamento. Cambia stagione da Home + Control e seleziona una programmazione già presente in ogni stagione. |
| Letture preliminari dei comandi | Prova un comando reversibile in Cloud Push entro un minuto da una lettura API riuscita e ripetilo dopo la finestra, in assenza di altri aggiornamenti API. Controlla `cloud_push.api_recovery.command_preflights_skipped` e le chiamate effettive per origine. |
| Regolazioni temporanee | Verifica manuale a tempo, preset Boost, durate 30/60/90, ciclo e arresto. Controlla anche una scadenza naturale, la scadenza mostrata in Home Assistant e il ritorno alla programmazione. |
| Spegnimento in raffrescamento | Lascia la casa in Programmazione. Seleziona **Spento** da app e da Home Assistant in due prove separate. Controlla modalità, setpoint e scadenza vuoti e azione climate. Scegli **Auto** e verifica il nuovo setpoint confermato. Un evento completo può aggiornare lo stato senza letture `webhook`. |
| Polling e recupero | Passa temporaneamente a **Solo ricezione**. Verifica che una variazione dall’app venga recuperata al polling successivo e che un comando reversibile da Home Assistant venga verificato via API. Ripristina Cloud Push e osserva la consegna di un nuovo evento. |
| Guasto transitorio, se osservato | Annota l’esito nella diagnostica e confrontalo con l’app prima di ripetere un comando. Verifica che le entità conservino l’ultimo stato valido durante il guasto e che tornino ad aggiornarsi quando l’API è disponibile. Gli errori controllati sono riprodotti nei test offline. |

Confronta per ogni prova l’esito, `webhook_v1.recent_events[].receipt_to_publication_ms` e la differenza di `netatmo_api.http_requests` per origine ed endpoint. `cloud_push.api_recovery` distingue ritentativi e verifiche. `command_preflight_requests_avoided` stima una lettura di inventario più una lettura per casa conosciuta per ogni verifica preliminare saltata. Misura a parte dall’app o dal display fino allo stato visibile in Home Assistant. Conserva in locale gli export completi e condividi conteggi e latenze aggregate. [Prove estese della 0.5.0](collaudo-0.5.0.md#prove-boost), [diagnostica webhook](collaudo-0.4.0.md#lettura-della-diagnostica).

Calcola i delta nella stessa sessione con `cloud_push.started_at_utc` e `cloud_push.uptime_seconds`. Nella sessione lunga della 0.5.0 sono state contate 624 consegne webhook e 604 applicazioni dirette. I 464 tentativi HTTP comprendono 433 richieste periodiche e 28 letture per 14 riconciliazioni riuscite. Tre tentativi sono terminati con HTTP 503. La latenza interna su 97 aggiornamenti diretti ha avuto mediana 3,848 ms e massimo 5,441 ms.

Nel confronto offline su una casa, un comando confermato via push passa da due letture e una scrittura a una scrittura quando il preflight è riutilizzabile. Il webhook completo Off in raffrescamento passa da due letture a zero. In cinque esecuzioni alternate di 100 webhook firmati con Core 2026.11.3, entrambe le versioni hanno effettuato zero richieste HTTP. La mediana della latenza di pubblicazione passa da 0,118 a 0,110 ms e la mediana del p95 da 0,189 a 0,201 ms. Ripeti sui due checkout con `PYTHONPATH=tests python -m unittest test_push_runtime.PushRuntimeTests.test_complete_push_batch_does_not_read_api_and_meets_offline_latency`.

## Verifica di indipendenza, un passaggio alla volta

1. Prendi nota delle voci Netatmo Enhanced, Netatmo Sync Fix e Netatmo ufficiale, delle entità utilizzate nelle automazioni e dei servizi che le invocano. Lascia le configurazioni salvate. Verifica che Netatmo Enhanced abbia un’app OAuth Netatmo Connect dedicata e una registrazione propria prima di disabilitare altre voci. Se il contesto dell’app è condiviso o incerto, mantieni la coesistenza.
2. Disabilita la voce **Netatmo Sync Fix** dalle impostazioni di Home Assistant. Verifica che Netatmo Enhanced continui a ricevere un webhook dopo una variazione dall’app e a confermare un comando e un ciclo periodico. Se una verifica fallisce, riabilita la voce prima di proseguire.
3. Prima di disabilitare **Netatmo** ufficiale, verifica quali entità, automazioni e dispositivi dipendono ancora dalla sua voce. Verifica di nuovo che l’app OAuth e le registrazioni siano distinte. La versione ufficiale può rimuovere le registrazioni webhook dell’app allo scaricamento e in caso di HTTP 409 alla registrazione. Due URL diversi nello stesso contesto OAuth condividono questo rischio. [Scaricamento della voce Netatmo in HA Core](https://github.com/home-assistant/core/blob/2026.11.3/homeassistant/components/netatmo/__init__.py#L124-L131), [registrazione e rimozione in pyatmo 9.9.0](https://github.com/jabesq-org/pyatmo/blob/v9.9.0/src/pyatmo/auth.py#L458-L499).
4. Quando le dipendenze sono state spostate e il contesto delle registrazioni è distinto, disabilita la voce ufficiale senza eliminarla. Verifica da Netatmo Enhanced una consegna webhook, un comando confermato e un ciclo periodico. Ripeti dopo un riavvio e verifica il normale rinnovo OAuth quando avviene. Conserva l’esito di ogni passaggio, compresi quelli ancora da osservare.
5. Per ripristinare la coesistenza, riabilita prima Netatmo ufficiale e poi Netatmo Sync Fix. Dopo ogni passaggio verifica consegna degli eventi e riferimenti delle automazioni. L’indipendenza sull’impianto è un esito di questa procedura.

## Rollback alla 0.5.0

Da **Impostazioni → Marketplace**, scegli `v0.5.0` dal menu delle versioni di Netatmo Enhanced e riavvia Home Assistant. Per installazione manuale usa la cartella `custom_components/netatmo_enhanced` dall’archivio `v0.5.0`. Mantieni la voce e le credenziali salvate, verifica modalità webhook, entità, storico e un normale aggiornamento. Se erano state disabilitate le altre integrazioni, riattivale nell’ordine indicato sopra.

## Preparazione della pre-release

Dopo revisione, CI verde e approvazione del manutentore, unisci la PR a `main`. Sul commit approvato verifica il manifest, prepara manualmente una bozza GitHub con tag `v0.6.0` e seleziona **Set as a pre-release**. La bozza va pubblicata quando si decide di avviare il collaudo sul campo. [Note di rilascio](release-notes-0.6.0.md), [gestione delle release GitHub](https://docs.github.com/en/repositories/releasing-projects-on-github/managing-releases-in-a-repository).

## Passaggio alla 1.0.0

1. Completa le verifiche essenziali e la prova di indipendenza sul BNS, compresi riavvio, rinnovo OAuth e rollback. Annota eventuali risultati ancora da osservare, come il recupero dopo un errore API durante un comando reale.
2. Confronta consegne, riconciliazioni, latenza e richieste API durante un periodo d’uso ordinario della 0.6.0. Verifica che ogni comando ripetuto o con esito incerto sia spiegabile dalle transizioni e dai contatori.
3. Dopo la revisione dei risultati, promuovi la versione stabile. Mantieni i limiti dei comandi privi di contratto pubblico per BNS e il cambio stagione nell’app Legrand.
