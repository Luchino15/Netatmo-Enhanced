# Collaudo Netatmo Enhanced 1.0.0-rc.4

Procedura per Smarther BNS su Raspberry Pi 4 ARM64, Home Assistant OS 18.5 e Core 2026.12.0. Esegui le prove in riscaldamento. Mantieni la dashboard attuale e il percorso Alexa già usato con RC3.

## Prima prova `cycle_boost`

1. Fai un backup. Quando `v1.0.0-rc.4` è disponibile, abilita **Pre-release** nella scheda Netatmo Enhanced del Marketplace, installa la versione e riavvia Home Assistant. [Installazione dal Marketplace](https://contributors.home-assistant.io/marketplace/guides/releases/).
2. Verifica voce, entità, credenziali, modalità Cloud Push, registrazione e conservazione della cronologia. Conserva una diagnostica iniziale.
3. Porta lo Smarther in **Programma** e verifica anche la modalità globale della casa.
4. Esegui lo stesso spegnimento tramite Alexa usato nel collaudo RC3.
5. Attendi **Antigelo** nella stanza con la casa ancora in Programmazione. Se cambia la modalità globale, annota il caso a parte.
6. Premi il pulsante Boost della dashboard esistente che richiama `netatmo_enhanced.cycle_boost`.
7. Verifica il ritorno confermato della stanza a Programma seguito da Boost a 30 minuti. Controlla la scadenza dalla seconda scrittura e la modalità globale della casa.
8. Scarica subito la diagnostica, anche in caso di esito incerto. Controlla prima quella prova e poi passa alle altre.

## Verifica del blocco RC3

Nelle due prove reali RC3, il ciclo Boost è rimasto a `not_sent` con `reason: state_changed`. Ogni tentativo ha effettuato `homesdata` e `homestatus` con successo. `selected_endpoints` e `writes` erano vuoti. Casa, stanza e stagione risultavano rispettivamente `schedule`, `hg` e `heating`, con modalità effettiva `hg`. Nella stessa sessione **Programma** ha ripristinato la stanza via `setstate` con conferma push. La sessione ha registrato 14 richieste HTTP riuscite, due push applicati, una riconciliazione e un polling periodico riuscito.

La RC2 inviava `max` direttamente e riceveva un rifiuto applicativo via HTTP 200. Nella RC3, il blocco avveniva prima di scegliere un endpoint di scrittura. In `_execute_command`, dopo le due letture e il controllo della coerenza API, la guardia confrontava le modalità con la coppia `schedule`/`hg` e richiedeva `reachable is True`. Le modalità registrate corrispondono alla coppia attesa. Lo stato API incoerente e un `reachable` esplicitamente falso avrebbero prodotto `unknown_control_state`. Il controllo di continuità `LocalFrostBoost.matches_scope()` richiedeva anch’esso un valore vero, ma si applicava dopo la selezione della scrittura. La diagnostica delle due prove lascia sconosciuto il valore reale di `reachable` e la relazione con l’aggiornamento di Core.

Sul commit RC3 pubblicato `683ca02`, le fixture con `reachable` nullo o assente riproducono l’errore `command_state_changed`, due letture riuscite, `not_sent` / `state_changed` e gli elenchi delle scritture vuoti. Lo stesso test passa in RC4. Dopo le due letture invia due `setstate` solo stanza, nell’ordine `home` confermato e `max` confermato. La scadenza del Boost parte dalla seconda scrittura e resta valida durante un eventuale ritentativo controllato.

## Protezioni e diagnostica

La raggiungibilità vera permette la sequenza se gli altri controlli passano. Una condizione esplicita di irraggiungibilità nello stato API o pubblicato blocca l’avanzamento. Se il campo è assente o nullo, la sequenza richiede una lettura API riuscita e uno stato coerente per identità, stagione, modalità e programma. Un valore malformato blocca la sequenza. Il riuso della cache continua a richiedere raggiungibilità esplicita. Dopo la prima scrittura servono una conferma affidabile di `home` e un nuovo controllo dello stato e dell’intento. Le protezioni contro concorrenza, eventi obsoleti, discontinuità del webhook e cambi esterni restano attive. In caso di successo parziale resta pubblicato l’ultimo stato verificato.

In `command_history.current_session` individua `cycle_boost` e conserva localmente `operation_id`, `result`, `reason`, le scritture e le conferme. `guard_reason` e `guard_stage` dettagliano il blocco e `preflight_coherent` indica il riscontro tra stato API e pubblicato. In `reachability` leggi i campi delle fasi raggiunte. `initial`, `raw_api` e `published` descrivono l’inizio e la verifica preliminare. `intermediate` riguarda il ritorno a Programma. `before_activation` e `before_activation_api` mostrano lo stato pubblicato e l’ultimo dato API consultato prima di `max`. `final` descrive lo stato al termine. Ogni osservazione riporta `status` (`reachable`, `unreachable` o `unknown`) e l’eventuale origine (`missing`, `null` o `invalid`). La RC4 legge gli archivi RC2 e RC3. Condividi dati aggregati o fixture sintetiche.

Per esempio, `device_unreachable` segnala una indisponibilità esplicita, `api_state_mismatch` una discrepanza tra gli stati e `intermediate_not_confirmed` la mancanza di conferma della prima fase. La fase `preflight` precede le scritture e `activate_boost` riguarda l’avvio di `max`. Un valore `unknown` può comparire anche in un comando confermato.

L’archivio RC2 ancora nella finestra di 48 ore è ricomparso dopo l’aggiornamento e il riavvio RC3. È il riscontro reale della persistenza dopo riavvio. I record scaduti seguono la normale conservazione.

## Compatibilità Home Assistant

La matrice esegue Python 3.12 senza Home Assistant Core e Python 3.14 con Core 2026.11.3 e 2026.12.0. Il controllo nativo del manifest e dell’ordinamento Marketplace della RC4 passa su entrambe le versioni Core. In 2026.12, `DeviceInfo` richiede l’accesso per attributo. L’adeguamento riguarda gli assert dei test e il sostituto usato dai test offline. Nel codice Core sono stati controllati coordinatore, voci di configurazione, webhook, Store e azioni climate. I test su entrambe le versioni coprono anche le traduzioni e le icone native.

## Benchmark offline RC4

Confronto sulla stessa macchina cloud, con Python 3.14.10, Core 2026.11.3 e trasporto simulato. Due blocchi da cinque serie alternate di 100 webhook autenticati per versione. Mediana e p95 sono le mediane delle dieci serie. Il massimo comprende tutte le serie.

| Versione | Mediana | p95 | Massimo | Richieste HTTP ogni 100 webhook |
|---|---:|---:|---:|---:|
| RC3 | 0,124 ms | 0,262 ms | 2,139 ms | 0 |
| RC4 | 0,143 ms | 0,272 ms | 2,525 ms | 0 |

Misura separata dei comandi simulati, 30 per percorso e cache disponibile per il caso ordinario. La configurazione della fixture è esclusa dai tempi.

| Percorso | Mediana RC3 | Mediana RC4 | Richieste per comando |
|---|---:|---:|---|
| Da Programma | 0,551 ms | 0,506 ms | Un `setstate` |
| Da Antigelo locale con `reachable: true` | 1,279 ms | 1,377 ms | `homesdata`, `homestatus` e due `setstate` |
| Da Antigelo locale con campo assente | Bloccato nella riproduzione | 1,409 ms | In RC4, le stesse due letture e due scritture |

Il dato assente non ha richiesto ulteriori letture per determinare la raggiungibilità. I tempi delle tabelle riguardano il simulatore. [Protocollo di benchmark](collaudo-1.0.0-rc.3.md#benchmark-offline-rc3).

## Prove successive

1. Ripeti il ritorno da Antigelo locale con preset **Boost** a 90 minuti e azione `netatmo_enhanced.set_boost` con durata esplicita. Prova il ciclo 30 → 60 → 90 → arresto e l’azione **Interrompi Boost**.
2. Verifica Manuale e Programma da Antigelo locale, poi Antigelo globale e ripristino. Lascia terminare naturalmente una breve regolazione manuale a tempo e controlla la scadenza.
3. In una sessione separata, prova l’indipendenza da Netatmo ufficiale e il rinnovo OAuth ordinario. Mantieni reversibili le modifiche. [Migrazione e ripristino](migrazione-netatmo-ufficiale.md#disabilitare-e-ripristinare).

## Rollback

Salva la diagnostica RC4 in locale. Scegli `v1.0.0-rc.3` nel menu delle versioni Marketplace e riavvia mantenendo la voce. Per un’installazione manuale usa `custom_components/netatmo_enhanced` dall’archivio RC3. Se serve Boost dalla RC3 mentre la stanza è in Antigelo locale, scegli **Programma**, attendi la conferma e poi avvia Boost.

Dopo revisione e completamento della CI il manutentore può preparare `v1.0.0-rc.4` come pre-release GitHub. I risultati della prova prioritaria sullo Smarther determinano il passaggio successivo. [Note RC4](release-notes-1.0.0-rc.4.md).
