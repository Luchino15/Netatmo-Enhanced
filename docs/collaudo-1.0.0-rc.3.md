# Collaudo Netatmo Enhanced 1.0.0-rc.3

Procedura mirata per Smarther BNS su Home Assistant Core 2026.11.3. Fai un backup, abilita **Pre-release** nella scheda Netatmo Enhanced del Marketplace, installa `v1.0.0-rc.3` quando è disponibile e riavvia mantenendo la voce esistente. Verifica che Cloud Push e **Conserva lo storico diagnostico dei comandi** abbiano le impostazioni precedenti. Esegui le prove in riscaldamento. La prova in modalità estiva può aspettare la normale commutazione dell’impianto. [Installazione dal Marketplace](https://contributors.home-assistant.io/marketplace/guides/releases/).

## Prove in riscaldamento

Con la casa in Programmazione, riproduci lo spegnimento Alexa con lo stesso percorso vocale usato durante il collaudo RC2. Verifica che l’Antigelo riguardi la stanza. Se la casa passa a un’altra modalità, registra il caso a parte. Attendi lo stato confermato dopo ogni azione e ripristina la configurazione iniziale tra le prove. [Identificare il percorso Alexa](compatibilita-alexa.md).

1. **Preset Boost.** Da Antigelo locale, scegli **Boost** nel popup climate e verifica il ritorno della stanza a Programma seguito dal Boost a 90 minuti.
2. **Boost 30 minuti.** Ripeti lo spegnimento Alexa, poi esegui `netatmo_enhanced.set_boost` con `duration: 30`. Verifica la scadenza dalla seconda scrittura.
3. **Ciclo Boost.** Riparti dall’Antigelo locale e invoca `netatmo_enhanced.cycle_boost` una volta per conferma. Verifica 30 → 60 → 90 → arresto. Le successive estensioni usano il percorso Boost ordinario.
4. **Ritorno a Programma.** Interrompi un Boost attivo con **Programma**. Verifica setpoint programmato, cancellazione della scadenza e azione climate coerente con il modulo.
5. **Regressione locale.** Dall’Antigelo locale prova una variazione manuale reversibile e il ritorno a **Programma**. Controlla una scrittura per ciascun comando. La scadenza naturale di una regolazione manuale a tempo resta una prova distinta.
6. **Regressione globale.** Imposta Antigelo globale e ripristina **Programma**. Verifica il ritorno della casa e della stanza al programma previsto.
7. **Cronologia.** Controlla le conferme separate della fase Programma e della fase Boost. Confronta la modalità globale prima e dopo, le richieste effettive e la scadenza finale.
8. **Riavvio.** Lascia attiva la conservazione diagnostica, riavvia Home Assistant e controlla che le operazioni precedenti ricompaiano in `command_history.previous_sessions`. Verifica una nuova consegna autenticata.

## Cronologia e riavvio

Il caso automatico si applica al riscaldamento con casa in `schedule` o `home`, stanza in `hg` e stato iniziale verificato con una lettura API. L’operazione usa `setstate` sulla stanza per `home`, poi `setstate` per `max` soltanto dopo una conferma push o API e un nuovo controllo di identità, raggiungibilità, stagione, modalità, programma e intento. La scadenza nasce all’invio di `max` e resta uguale in caso di ritentativo controllato. Un nuovo comando, un cambiamento incompatibile, la perdita di una conferma attendibile o un’interruzione della continuità push possono fermare la sequenza. Se la prima fase è confermata e la seconda fallisce, resta pubblicato l’ultimo stato verificato e il messaggio distingue Programma confermato da Boost non confermato. Per tornare in Antigelo serve un comando esplicito. Un’eventuale riconciliazione successiva aggiorna lo stato pubblicato.

In `command_history.current_session` segui un solo `operation_id` per entrambe le scritture, marcate come `release_local_frost_guard` e `activate_boost`. `intermediate_confirmation` riguarda il ritorno a Programma. `confirmation` riguarda il Boost verificato. `result: partial` segnala che Programma è stato confermato e la sequenza si è interrotta prima della conferma finale. `http_status` descrive il trasporto, `application_outcome` descrive l’accettazione e `application_error_codes` include eventuali codici numerici ammessi. Registra separatamente durata del comando, `receipt_to_publication_ms`, `http_request_count` e `retry_count`. Condividi soltanto aggregati o esempi sintetici.

La RC2 ha recuperato dieci operazioni dopo una ricarica della voce. Il riavvio completo resta da verificare sul dispositivo. I test automatici coprono anche la rimozione definitiva della sola voce interessata e l’annullamento dei salvataggi differiti. Per il collaudo sull’impianto mantieni la voce esistente.

## Riferimento RC2

Il collaudo sullo Smarther ha confermato separatamente Antigelo locale → Programma e Programma → Boost, oltre al passaggio diretto a Manuale standard e a tempo. Tre avvii diretti di Boost da Antigelo locale hanno ricevuto HTTP 200 con rifiuto applicativo. Due HTTP 503 consecutivi riguardavano invece una verifica preliminare di Programma e hanno lasciato il comando senza scrittura. La sessione prima della ricarica ha contato 29 webhook applicati, 25 eventi senza refresh indotto, quattro riconciliazioni riuscite e 44 tentativi HTTP, di cui 42 riusciti.

La latenza interna di quei 25 eventi push ha avuto mediana 4,602 ms e massimo 6,540 ms. Il benchmark offline RC2 su 100 webhook completi per serie ha registrato mediana 0,119 ms, p95 0,277 ms, massimo 1,545 ms e zero richieste HTTP. [Metodo del benchmark offline](collaudo-1.0.0-rc.2.md#benchmark-offline-cloud-push).

## Benchmark offline RC3

Con Home Assistant Core 2026.11.3 e Python 3.14.10 in cloud, cinque serie alternate per versione hanno misurato la pubblicazione interna di 100 webhook completi e firmati ciascuna. Mediana e p95 sono le mediane delle cinque serie. Il massimo comprende tutte le serie.

| Versione | Mediana | p95 | Massimo | Richieste HTTP ogni 100 webhook |
|---|---:|---:|---:|---:|
| RC2 | 0,110 ms | 0,207 ms | 0,578 ms | 0 |
| RC3 | 0,112 ms | 0,223 ms | 0,492 ms | 0 |

La prova separata dei comandi RC3 usa risposte HTTP simulate e callback firmati, con tre esecuzioni preliminari e 30 misure alternate per caso. Il coordinatore parte con una verifica API recente e la registrazione webhook disponibile. Le misure escludono l’avvio della fixture e coprono esecuzione e conferme nel simulatore. I tempi di rete e dello Smarther si misurano sul campo.

| Comando simulato | Mediana | p95 | Massimo | Richieste per comando |
|---|---:|---:|---:|---|
| Programma → Boost | 0,655 ms | 2,544 ms | 3,164 ms | Un `setstate` |
| Antigelo locale → Programma → Boost | 1,629 ms | 4,606 ms | 4,636 ms | `homesdata`, `homestatus` e due `setstate` |

## Collaudo separato di indipendenza

Dopo la verifica mirata RC3, esegui la disattivazione reversibile di Netatmo ufficiale. Controlla consegna webhook, comandi, almeno un ciclo di polling di sicurezza, un rinnovo OAuth ordinario e il comportamento durante l’uso quotidiano. Prova il secondo termostato quando sarà installato. [Migrazione e ripristino](migrazione-netatmo-ufficiale.md#disabilitare-e-ripristinare).

## Rollback

Salva la diagnostica RC3 in locale. Per consultare le operazioni `partial` e i dettagli delle due fasi dopo il rollback serve questo export. Scegli `v1.0.0-rc.2` nel menu delle versioni Marketplace e riavvia mantenendo la voce. Per un’installazione manuale usa la cartella `custom_components/netatmo_enhanced` dell’archivio della RC2. Verifica registrazione webhook, entità, impostazioni e cronologia diagnostica. Per avviare Boost dalla RC2 quando la stanza è in Antigelo locale, scegli **Programma**, attendi la conferma e poi avvia Boost.

Dopo revisione e CI verde il manutentore può preparare `v1.0.0-rc.3` come pre-release GitHub. La sequenza automatica e i riscontri ancora aperti sul campo determinano il passaggio alla stabile. [Note RC3](release-notes-1.0.0-rc.3.md).
