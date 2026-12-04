# Netatmo Enhanced 1.0.0-rc.4

Integrazione non ufficiale per BTicino Smarther BNS su Home Assistant. La modalità **Aggiornamento diretto (Cloud Push)** usa i dati autenticati del webhook Netatmo, con polling di riserva. Questa release candidate corregge il controllo della raggiungibilità prima del Boost da Antigelo locale. L’aggiornamento conserva voce d’integrazione, entità e storico. [Collaudo RC4](docs/collaudo-1.0.0-rc.4.md), [guida alla migrazione](docs/migrazione-netatmo-ufficiale.md).

## Installazione tramite Marketplace (Home Assistant 2026.11+)

A installazione esistente, abilita **Pre-release** sulla scheda Marketplace del repository quando la RC4 è disponibile. Installa l’aggiornamento e riavvia Home Assistant mantenendo la stessa voce d’integrazione. Per la prima installazione aggiungi `https://github.com/Luchino15/Netatmo-Enhanced` da **Impostazioni → Marketplace → Aggiungi da link**. [Installazione, collaudo e rollback](docs/collaudo-1.0.0-rc.4.md).

Per installare manualmente, fai un backup, sostituisci `/config/custom_components/netatmo_enhanced/` con la cartella omonima dall’archivio sorgente della versione scelta e riavvia Home Assistant mantenendo la voce d’integrazione. Nelle installazioni nuove i webhook partono disattivati. Negli aggiornamenti si conserva la modalità già impostata.

L’icona **Quadrante** rappresenta il termostato con due frecce per riscaldamento e raffrescamento. Home Assistant carica icona e logotipo da `custom_components/netatmo_enhanced/brand/`, con varianti ad alta risoluzione e per il tema scuro. [Anteprime e sorgenti](docs/brand/README.md), [asset locali Home Assistant](https://contributors.home-assistant.io/marketplace/guides/integrations/).

## Interfaccia e migrazione

Le etichette di modalità e stagione si adattano all’italiano e all’inglese. Le icone native aiutano a leggere preset, stato e programmazione, con gli stessi valori usati nelle automazioni. Nel selettore climate in italiano, **Programma** corrisponde al valore `schedule`. Per **Manuale** o **Spento** consulta anche il sensore Modalità o gli attributi del climate. I menu HVAC e preset, le proporzioni del popup e i colori del quadrante sono gestiti dal frontend. Il sensore **Stagione** distingue Riscaldamento da Raffrescamento anche a impianto inattivo.

Per passare da Netatmo ufficiale, copia gli effettivi ID delle quattro entità corrispondenti dalla tua istanza e aggiorna una dashboard o automazione alla volta. La guida include i cambi di azione e la procedura reversibile per disabilitare l’integrazione precedente. [Migrazione da Netatmo ufficiale](docs/migrazione-netatmo-ufficiale.md).

Per Alexa, verifica quale entità esponi con Home Assistant Cloud e prova i comandi su un alias temporaneo. [Compatibilità Alexa e prova controllata](docs/compatibilita-alexa.md).

## Boost e regolazione manuale

Il preset **Boost** avvia un ciclo di 90 minuti nella stagione attiva. Per scegliere la durata, passare alla successiva o interrompere Boost, usa le azioni della tabella. Seleziona come destinazione l’entità climate di Netatmo Enhanced. Le azioni sono disponibili in **Strumenti per sviluppatori → Azioni**, negli script e nelle automazioni.

| Azione | Parametri e comportamento |
|---|---|
| `netatmo_enhanced.set_boost` | `duration` in minuti, a scelta tra `30`, `60` e `90`. |
| `netatmo_enhanced.cycle_boost` | Avvia 30 minuti se inattivo, poi passa a 60, a 90 e infine interrompe Boost. Il ciclo usa la durata confermata se nota. |
| `netatmo_enhanced.stop_boost` | Termina Boost restituendo il controllo alla modalità applicabile alla stanza. |
| `netatmo_enhanced.set_manual_temperature` | `temperature` in °C a passi di 0,5 e `duration` in minuti interi da 1 a 720. Intervallo 7–30 °C in riscaldamento e 16–30 °C in raffrescamento. |

La scadenza effettiva dell’override viene dal termostato ed è visibile nel sensore **Scadenza regolazione temporanea** quando comunicata. Senza una scadenza attiva, Home Assistant mostra **Sconosciuto**. La scheda Entità può mostrare l’ora e il tempo residuo senza nuove letture API. Se all’avvio è presente un Boost di durata iniziale sconosciuta, usa **Imposta Boost** con una durata esplicita oppure **Interrompi Boost**. Il valore residuo da solo non identifica la durata di partenza. [Esempio di scheda Entità](docs/collaudo-0.5.0.md#prove-boost).

Durante Boost il termostato può comunicare un setpoint nullo. In quel caso la temperatura richiesta resta vuota e l’azione climate segue lo stato del modulo. Lo Smarther può avviare Boost dall’app o dal display, con durate di 30, 60 e 90 minuti. [Manuale BTicino Smarther2](https://www.bticino.it/sites/default/files/2025-04/catalogo-smarther2-manuale-utente.pdf).

Il collaudo della 0.5.0 ha verificato Boost in riscaldamento e in raffrescamento sullo Smarther BNS. Le azioni usano l’API pubblica Home + Control e attendono la conferma del dispositivo. [API Netatmo `setstate`](https://dev.netatmo.com/apidocumentation/control#setstate) · [Prove Boost sul termostato](docs/collaudo-0.5.0.md#prove-boost).

Con la RC2 lo Smarther ha rifiutato il Boost diretto da Antigelo locale anche con HTTP 200. La RC3 ha introdotto due passaggi locali, confermati separatamente sul dispositivo. Due tentativi RC3 si sono fermati dopo la lettura preliminare e prima di qualsiasi scrittura. In laboratorio lo stesso esito è riproducibile con `reachable` nullo o assente. Le diagnostiche reali RC3 lasciano aperta la causa esatta. [Evidenza e riproduzione](docs/collaudo-1.0.0-rc.4.md#verifica-del-blocco-rc3).

In riscaldamento, con la casa in `schedule` o `home` e la stanza in `hg`, la sequenza verifica lo stato con le API, invia `setstate` con `therm_setpoint_mode=home`, attende la conferma e ricontrolla stato e intento prima di inviare `setstate` con `therm_setpoint_mode=max`. La durata decorre dalla seconda scrittura. La RC4 può proseguire con raggiungibilità sconosciuta se stato API e stato pubblicato sono coerenti. La raggiungibilità esplicitamente falsa blocca le scritture e il riuso della cache continua a richiedere un valore vero. Lo stato globale della casa è preservato.

Se il contesto cambia, la sequenza si ferma prima della scrittura successiva. Se il ripristino locale riesce e Boost fallisce, Home Assistant mantiene l’ultimo stato verificato e segnala l’esecuzione parziale. Il Boost ordinario e il passaggio a Manuale continuano a usare i propri percorsi. La sequenza automatica richiede ancora il collaudo sullo Smarther. [Prova prioritaria dalla dashboard](docs/collaudo-1.0.0-rc.4.md#prima-prova-cycle_boost).

## Raffrescamento e programmazione

In raffrescamento Home Assistant espone **Spento** e **Auto**. Un evento di spegnimento può azzerare setpoint e scadenza. Con la casa in Programmazione, **Auto** ripristina la modalità automatica della stanza e mostra il nuovo setpoint quando viene confermato. Il selettore mostra le programmazioni della stagione attiva. Il cambio stagione si esegue in Home + Control. In riscaldamento l’integrazione espone **Antigelo**. [Cambio stagione su Smarther](https://support.legrand.com/hc/en-us/articles/27800001882642-How-can-I-switch-from-heating-to-cooling-mode-on-my-Smarther-with-Netatmo-smart-thermostat), [API Netatmo `setstate`](https://dev.netatmo.com/apidocumentation/control#setstate).

## Modalità webhook

Apri **Impostazioni → Dispositivi e servizi → Netatmo Enhanced → Configura** e scegli la modalità.

| Modalità | Aggiornamento delle entità |
|---|---|
| Disattivato | Polling periodico e letture API richieste da Home Assistant o dai comandi. |
| Solo ricezione | Stesse letture API, con diagnostica delle notifiche webhook autenticate. |
| Ricezione e aggiornamento API | Le notifiche pertinenti avviano un ciclo API accorpato, con almeno 60 secondi dall’inizio dell’ultima lettura del coordinatore. |
| Aggiornamento diretto (Cloud Push) | I campi supportati aggiornano subito le entità. I dati incompleti o ambigui possono avviare la riconciliazione API con lo stesso intervallo minimo. Con il polling abilitato in Home Assistant, la verifica di riserva continua ogni 10 minuti. |

Il passaggio tra le modalità si applica alla voce già caricata. Per tornare alla strategia con lettura API dopo i webhook seleziona **Ricezione e aggiornamento API**. Per ripristinare la versione precedente, installala dal Marketplace oppure dal relativo archivio sorgente, conservando la voce esistente. [Rollback e verifica](docs/collaudo-1.0.0-rc.4.md#rollback).

La classificazione Marketplace `cloud_polling` resta valida per la configurazione predefinita e per le modalità precedenti. La sola modalità diretta usa Cloud Push come sorgente primaria con polling di riserva.

## Ricezione e aggiornamento

- Con proxy o tunnel, inoltra `POST /api/webhook/<id>` all’URL esterno HTTPS di Home Assistant preservando corpo e intestazione `X-Netatmo-secret`. Tratta il percorso completo come riservato.
- La firma HMAC-SHA256 viene verificata sul corpo originale con il client secret dell’applicazione personale e un confronto a tempo costante. L’adattatore accetta corpi fino a 256 KiB e concede fino a 3 secondi per leggerli. Una firma mancante o errata viene rifiutata con HTTP 403.
- L’identificativo casa può arrivare come `home_id` o `home.id` nella radice o in `extra_params`. La modalità diretta aggiorna i campi presenti per case, stanze e moduli già noti. Gli aggiornamenti tengono conto del singolo campo o gruppo di campi e di `sequence_id` quando disponibile. La modalità globale, la modalità stanza, la stagione e la programmazione rimangono distinte. Lo stato operativo deriva dalle richieste del modulo e il setpoint resta quello comunicato dal termostato, anche durante il preriscaldamento.
- Una programmazione sconosciuta, una topologia cambiata o dati ambigui fanno accodare una verifica API. Un evento riconosciuto che lascia lo stato invariato evita questa lettura. Le risposte API che si sovrappongono a un push conservano i campi più recenti e la protezione si esaurisce dopo una finestra limitata. Verifiche ravvicinate vengono accorpate. Dopo l’aggiunta di un nuovo Smarther, ricarica la voce per creare le sue entità.

## Comandi e recupero API

- In Cloud Push, la verifica preliminare di un comando può riutilizzare lo stato del coordinatore quando la registrazione è confermata, il dispositivo è raggiungibile, l’ultima lettura riuscita risale a non più di 60 secondi e la voce è priva di riconciliazioni o ambiguità pendenti. Negli altri casi verifica con le API. Il polling di riserva resta a 10 minuti.
- Le letture con errori HTTP 502, 503, 504 o errori di rete transitori possono effettuare un solo ritentativo per endpoint. L’attesa inline va da due a otto secondi secondo `Retry-After`. Se l’attesa è più lunga, le letture successive rispettano la scadenza indicata. Il cooldown 429 resta separato.
- Una scrittura con esito incerto viene verificata con un push autenticato compatibile ricevuto dopo l’invio oppure con le API. Un secondo invio è ammesso per alcuni comandi espliciti se due letture attendibili confermano lo stato precedente, il contesto e l’intento sono ancora validi e l’eventuale scadenza è ancora futura. Il normale setpoint manuale ha una durata implicita e segue la sola verifica dell’esito.
- In riscaldamento, **Programma** chiude un override manuale o un Antigelo locale con `setstate` se la casa è già in Programmazione. Per un Antigelo globale ripristina la programmazione con `setthermmode`. Se anche la stanza è in Antigelo, interviene sulla stanza soltanto dopo aver confermato il ripristino globale e ricontrollato l’override locale. [Casi di collaudo del ripristino](docs/collaudo-1.0.0-rc.2.md#ritorno-a-programma).

## Registrazione webhook v1

| Endpoint | Comportamento |
|---|---|
| `GET /webhooks/v1/` | Elenca le registrazioni per l’autorizzazione corrente. Il formato `body: [{ "url": "…" }]` è confermato dal client pyatmo. |
| `POST /webhooks/v1/` | Aggiunge un singolo URL da un oggetto JSON con chiave `url`. La consegna dipende dagli scope concessi e dall’abilitazione dell’app. HTTP 409 indica il limite di registrazione. |

L’host API è `https://api.netatmo.com`. Il codice usa il percorso senza slash finale adottato dal client pyatmo e disabilita i redirect. Fa un GET all’avvio della modalità webhook e un solo POST se il GET restituisce un elenco valido e l’URL manca. Se il POST risponde 2xx senza confermare l’URL, attende due secondi e fa al massimo un GET di verifica, soggetto al cooldown esistente. Un 409 lascia intatte le registrazioni. La disattivazione rimuove la rotta locale. L’URL remoto può rimanere registrato e occupare uno slot, anche dopo un rollback o un cambio di dominio.

## Diagnostica e limiti

- Scarica la diagnostica dal menu della voce **Netatmo Enhanced** in **Impostazioni → Dispositivi e servizi**. Contiene fino a 100 eventi autenticati e 40 eventi di controllo, con esiti, identificativi pseudonimizzati, latenze e contatori HTTP e del coordinatore. Il tempo dalla ricezione alla pubblicazione misura il tratto interno a Home Assistant. [Diagnostica dei controlli e misurazione](docs/collaudo-0.5.0.md#preparazione-e-misurazione).
- `command_history` registra fino a 100 comandi delle ultime 48 ore. Un Boost in due fasi compare come una sola operazione, con scritture e conferme distinte per ripristino e attivazione. L’esito applicativo è separato dallo stato HTTP e può includere codici numerici ammessi. **Conserva lo storico diagnostico dei comandi**, disattivata per impostazione predefinita, salva l’archivio in Home Assistant. L’azione amministrativa `netatmo_enhanced.clear_command_history` cancella la cronologia delle voci caricate. La rimozione definitiva di una voce elimina il suo archivio. [Verifica della cronologia](docs/collaudo-1.0.0-rc.3.md#cronologia-e-riavvio).
- Per il Boost da Antigelo locale, `guard_reason` e `guard_stage` dettagliano un eventuale blocco. `preflight_coherent` riassume il riscontro tra i dati API e lo stato pubblicato. `reachability` mostra la raggiungibilità osservata nelle varie fasi e, quando disponibile, l’origine del valore sconosciuto. [Lettura della diagnostica RC4](docs/collaudo-1.0.0-rc.4.md#protezioni-e-diagnostica).
- `invalid_external_https_url` indica che Home Assistant non ha fornito un URL esterno HTTPS utilizzabile. `get_http_401` o `post_http_401` indicano un problema di autorizzazione e `403` può dipendere dall’abilitazione dell’app. Un `post_http_409` lascia intatte le registrazioni esistenti. Dopo aver risolto la causa, ricarica la voce per ripetere il GET. Per un 429 attendi la scadenza del cooldown.
- Un aggiornamento API completo legge l’inventario e lo stato di ogni casa con Smarther BNS. Il cooldown HTTP 429 parte da almeno 15 minuti, può essere prolungato da `Retry-After` ed è locale alla voce. La sezione `cloud_push` include `api_recovery`, `started_at_utc` e `uptime_seconds` per attribuire recuperi e confrontare prove della stessa sessione.
- La RC3 ha confermato il ritorno locale a Programma e il recupero dell’archivio RC2 dopo aggiornamento e riavvio. Il passaggio automatico in due fasi e la verifica di indipendenza richiedono ulteriori riscontri sull’impianto. [Procedura e misurazione](docs/collaudo-1.0.0-rc.4.md).

Test da eseguire dalla radice dell’archivio con `python -m unittest discover -s tests -v`.

Riferimenti per registrazione, autenticazione e ricezione. [Netatmo Connect Webhooks](https://dev.netatmo.com/apidocumentation/webhooks), [costanti pyatmo](https://github.com/jabesq-org/pyatmo/blob/development/src/pyatmo/const.py), [registrazioni pyatmo](https://github.com/jabesq-org/pyatmo/blob/development/src/pyatmo/auth.py), [webhook HA Core 2026.11.3](https://github.com/home-assistant/core/blob/2026.11.3/homeassistant/components/webhook/__init__.py), [OAuth HA Core 2026.11.3](https://github.com/home-assistant/core/blob/2026.11.3/homeassistant/helpers/config_entry_oauth2_flow.py).
