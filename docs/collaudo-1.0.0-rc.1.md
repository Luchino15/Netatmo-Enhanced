# Collaudo Netatmo Enhanced 1.0.0-rc.1

Procedura per Smarther BNS su Raspberry Pi 4 ARM64, Home Assistant OS 18.5 e Core 2026.11.3. Verifica le prove in ordine e ripristina i valori iniziali al termine di ogni gruppo.

## Installazione e interfaccia

1. Fai un backup. Quando `v1.0.0-rc.1` è pubblicata come pre-release, abilita **Pre-release** nella scheda Netatmo Enhanced in **Impostazioni → Marketplace**, installa la versione e riavvia. Mantieni voce, modalità webhook e credenziali già configurate. Confronta gli ID delle entità, lo storico e lo stato della registrazione. [Aggiornamenti Marketplace](https://contributors.home-assistant.io/marketplace/guides/releases/).
2. Nelle preferenze del tuo profilo, prova italiano e inglese. In **Riscaldamento** verifica i preset Programmazione, Fuori casa, Antigelo e Boost. In **Raffrescamento** verifica Programmazione e Boost e il controllo HVAC **Spento**. Controlla sensori Modalità e Stagione, attributi climate, icone delle programmazioni e icona **Quadrante** nei temi chiaro e scuro. Ripristina le preferenze iniziali.
3. Con un override attivo controlla **Manuale** e **Scadenza regolazione temporanea**. Il selettore nativo dei preset mostra le opzioni che può inviare. Dove il selettore lascia vuota la modalità corrente, leggi Manuale o Spento nel sensore Modalità e negli attributi. I colori dei controlli HVAC dipendono dal tema e dal frontend. [Selettore climate e visualizzazione degli stati](https://github.com/home-assistant/frontend/blob/20261028.8/src/dialogs/more-info/controls/more-info-climate.ts#L220-L264).
4. Apri il dettaglio dei sensori, **Storico** e **Attività** per confrontare gli stati. In **Strumenti per sviluppatori → Stati** e nei dati delle azioni YAML verifica i valori tecnici, come `schedule` e `heating`. In **Azioni** e nell’editor di automazioni verifica che le azioni Netatmo Enhanced si possano cercare per nome senza doverle eseguire. [Formattazione degli stati nel frontend](https://github.com/home-assistant/frontend/blob/20261028.8/src/common/entity/compute_state_display.ts#L274-L290).

## Comandi e recupero

| Prova | Controllo |
|---|---|
| Riscaldamento | Imposta un setpoint manuale a tempo da Home Assistant e verifica che app, sensore della modalità e scadenza concordino. Torna in Programmazione e seleziona un programma esistente. |
| Raffrescamento | Cambia stagione da Home + Control. Avvia Boost da una delle interfacce e interrompilo dall’altra. Con la casa in Programmazione, usa Spento e poi Auto da Home Assistant. Verifica il setpoint vuoto in Spento e quello effettivo al ritorno in Auto. |
| Finestra di 60 secondi | In Cloud Push, con registrazione verificata e senza riconciliazioni pendenti, esegui un comando reversibile entro 60 secondi da una lettura API riuscita. Ripeti dopo la finestra, evitando che una lettura intermedia la riapra. Controlla `cloud_push.api_recovery.command_preflights_skipped` e le letture `command` di `homesdata` e `homestatus`. |
| Polling e fallback | Con polling abilitato, osserva un ciclo periodico anche durante il traffico webhook. Passa temporaneamente a **Solo ricezione** e verifica aggiornamento periodico e conferma API di un comando reversibile. Ripristina Cloud Push e osserva un nuovo push. Se incontri un guasto API, confronta la diagnostica con l’app prima di ripetere il comando. |

Salva la diagnostica prima e dopo ogni gruppo. Usa `cloud_push.started_at_utc` e `uptime_seconds` per confrontare i delta nella stessa sessione. Misura `receipt_to_publication_ms` e il tempo visibile dall’app separatamente. Confronta tentativi HTTP per origine ed endpoint. In una casa, un comando compatibile confermato dal push evita le due letture `command` della verifica preliminare quando riusa lo stato. Invia soltanto conteggi e tempi aggregati se condividi i risultati. [Diagnostica e misure 0.6.0](collaudo-0.6.0.md#prove-e-misure).

Nel ciclo documentato della 0.6.0 si sono osservati 34 eventi firmati, 9 comandi confermati da push e 45 tentativi HTTP, di cui 42 riusciti e tre 503. Sono stati registrati due ritentativi di lettura, una scrittura incerta verificata e zero 429. Nei 17 campioni di sola pubblicazione push la latenza interna ha avuto mediana 4,907 ms e massimo 5,915 ms. La prova della finestra di 60 secondi resta da confermare sull’impianto.

### Confronto offline Cloud Push

Cinque esecuzioni alternate da 100 webhook firmati per versione, nella stessa istanza cloud con Home Assistant Core 2026.11.3, Python 3.14 e trasporto Netatmo simulato. I tempi misurano dalla ricezione alla pubblicazione interna. Il massimo è il maggiore fra tutti i campioni, mediana e p95 sono le mediane dei cinque valori per versione.

| Versione | Mediana | p95 | Massimo osservato | Richieste HTTP per 100 eventi |
|---|---:|---:|---:|---:|
| `0.6.0` | 0,141 ms | 0,228 ms | 0,950 ms | 0 |
| `1.0.0-rc.1` | 0,121 ms | 0,257 ms | 2,177 ms | 0 |

Per ripetere il test dalla radice di ciascuna versione, con Core installato nell’ambiente Python.

```sh
PYTHONPATH=tests python -m unittest -q test_push_runtime.PushRuntimeTests.test_complete_push_batch_does_not_read_api_and_meets_offline_latency
```

## Indipendenza e rollback

1. Completa la [migrazione per gruppi di riferimenti](migrazione-netatmo-ufficiale.md), mantenendo disponibili le integrazioni necessarie. Dopo la sospensione di Sync Fix e il riavvio con la 0.6.0 sono stati osservati due eventi applicati direttamente, sei richieste API riuscite e un comando confermato da push. La prova con Netatmo ufficiale disabilitata è ancora da eseguire.
2. Verifica registrazione webhook, push, comando e polling con Netatmo ufficiale disabilitata e ripeti dopo un riavvio. Durante il funzionamento ordinario, quando avviene il normale rinnovo OAuth, verifica una lettura API riuscita. Mantieni il risultato del rinnovo in attesa se il ciclo non cade nella finestra di collaudo.

### Rollback alla 0.6.0

Scegli `v0.6.0` dal menu versioni in **Impostazioni → Marketplace** e riavvia mantenendo la voce Enhanced. Per l’installazione manuale usa la cartella `custom_components/netatmo_enhanced` dall’archivio `v0.6.0`. Verifica ID, storico, credenziali, modalità e consegna webhook. Se occorre ripristinare la coesistenza, riabilita Netatmo ufficiale e poi Sync Fix se era attivo e ripristina i riferimenti dall’inventario. [Ripristino della migrazione](migrazione-netatmo-ufficiale.md#disabilitare-e-ripristinare).

## Preparare la stabile

Dopo revisione, autorizzazione e CI verde, il manutentore prepara la release GitHub `v1.0.0-rc.1` sull’esatto commit approvato, seleziona **Set as a pre-release** e usa le note RC1. Per la stabile, completa le verifiche su interfaccia, comandi, finestra di 60 secondi, indipendenza, rinnovo OAuth e rollback. Dopo la revisione dei risultati, allinea il manifest a `1.0.0`, verifica la CI e pubblica la stabile. Una nuova candidata serve soltanto se emerge un problema bloccante. [Note RC1](release-notes-1.0.0-rc.1.md), [gestione delle release GitHub](https://docs.github.com/en/repositories/releasing-projects-on-github/managing-releases-in-a-repository).
