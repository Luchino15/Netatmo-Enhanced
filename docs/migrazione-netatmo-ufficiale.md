# Migrazione delle entità Smarther da Netatmo ufficiale

Sposta un riferimento alla volta mentre entrambe le integrazioni sono disponibili. Prima di modificare dashboard e automazioni, fai un backup di Home Assistant e annota gli ID usati oggi. Verifica che Netatmo Enhanced usi la propria applicazione Netatmo Connect e riceva webhook anche con Netatmo Sync Fix sospeso.

## Associare le quattro entità

In **Impostazioni → Dispositivi e servizi → Entità**, filtra prima per **Netatmo** e poi per **Netatmo Enhanced**. Apri le entità corrispondenti e copia gli `entity_id` dalle impostazioni. In **Strumenti per sviluppatori → Stati** verifica valore e attributi. Gli ID di questa tabella sono esempi. Home Assistant assegna gli ID nell’istanza e il nome mostrato può dipendere dalla lingua o da una personalizzazione. [Individuare e modificare gli ID in Home Assistant](https://www.home-assistant.io/docs/configuration/customizing-entities/).

| Entità Netatmo ufficiale | Corrispondente Netatmo Enhanced | Esempi di ID |
|---|---|---|
| Schedule | Selezione programmazione | `select.esempio_ufficiale_schedule` → `select.esempio_enhanced_programmazione` |
| Entità climate della stanza | Entità climate Netatmo Enhanced dello Smarther | `climate.esempio_ufficiale` → `climate.esempio_enhanced` |
| Setpoint end time | Scadenza regolazione temporanea | `sensor.esempio_ufficiale_scadenza` → `sensor.esempio_enhanced_scadenza` |
| Umidità | Umidità | `sensor.esempio_ufficiale_umidita` → `sensor.esempio_enhanced_umidita` |

La scadenza Enhanced è un timestamp della regolazione manuale o Boost se il dispositivo l’ha comunicata. Verifica sia un ciclo attivo sia il ritorno alla programmazione. L’umidità è espressa in percentuale.

## Compatibilità dei controlli

| Uso da verificare | Passaggio a Netatmo Enhanced |
|---|---|
| Setpoint standard | Mantieni `climate.set_temperature` e cambia la destinazione. Il campo è `temperature` nell’unità di Home Assistant. |
| Preset | `climate.set_preset_mode` usa `schedule`, `away`, `frost_guard` e `boost` in riscaldamento, `schedule` e `boost` in raffrescamento. Nel menu italiano `schedule` è **Programma**. `manual` è lo stato risultante da un setpoint manuale. |
| Modalità HVAC | Usa `climate.set_hvac_mode` con `auto` per la programmazione e `off` per spegnere in raffrescamento. In raffrescamento, **Auto** richiede che la casa sia in Programmazione. Il comando ufficiale `heat` avvia Boost e va migrato come tale se quello era l’intento. |
| Boost | Usa il preset `boost` per 90 minuti oppure `netatmo_enhanced.set_boost` con `duration` pari a 30, 60 o 90. Le azioni `netatmo_enhanced.stop_boost` e `netatmo_enhanced.cycle_boost` gestiscono arresto e ciclo. |
| `climate.turn_on` / `climate.turn_off` | Per l’uso sul BNS, scegli l’azione di modalità HVAC appropriata. Verifica anche cosa invoca una scheda o un assistente vocale. |
| `netatmo.set_schedule` | Sostituiscila con `select.select_option` sul selettore Enhanced. Usa `option` con l’etichetta esatta di una programmazione della stagione attiva. |
| `netatmo.set_temperature_with_time_period` | Usa `netatmo_enhanced.set_manual_temperature` su climate Enhanced. Imposta `temperature` in °C e `duration` in minuti interi da 1 a 720. |
| Scadenze con ora assoluta | Un’azione `set_temperature_with_end_datetime` richiede una conversione esplicita in una durata intera, nei limiti sopra. Per `set_preset_mode_with_end_datetime` mantieni il flusso ufficiale se serve un preset globale temporizzato. |
| `netatmo.clear_temperature_setting` | Per tornare in Programmazione usa `auto` o `schedule`, dopo aver verificato la modalità globale. Se la casa è già in Programmazione, in riscaldamento il comando può chiudere un override manuale o un Antigelo della stanza. Se l’Antigelo è globale, `schedule` ripristina la programmazione della casa. Per terminare solo Boost usa `netatmo_enhanced.stop_boost`. |
| Attributi o stati usati nei template | Confronta `hvac_action`, `preset_mode`, `temperature`, `current_temperature` e `current_humidity` negli stati effettivi. Enhanced espone `selected_schedule`, `temperature_control_mode` e `netatmo_setpoint_mode`. Sostituisci i riferimenti a `selected_schedule_id` e `heating_power_request` con logica verificata sul selettore o sull’azione climate, secondo lo scopo del template. |

In raffrescamento usa Home + Control per **Assente** quando disponibile. Il cambio stagione si effettua da Home + Control. In riscaldamento usa il preset **Antigelo** per richiedere quella modalità. [Clima ufficiale in HA Core 2026.11.3](https://github.com/home-assistant/core/blob/2026.11.3/homeassistant/components/netatmo/climate.py), [azioni Netatmo ufficiali](https://github.com/home-assistant/core/blob/2026.11.3/homeassistant/components/netatmo/services.yaml).

Esempio di regolazione manuale a tempo con destinazione e valori di prova.

```yaml
action: netatmo_enhanced.set_manual_temperature
target:
  entity_id: climate.esempio_enhanced
data:
  temperature: 21.5
  duration: 30
```

## Aggiornare i riferimenti

1. **Dashboard.** Cambia le entità nelle schede termostato, sensori, grafici e condizioni di visibilità. Cambia anche le destinazioni dei pulsanti e delle azioni al tocco.
2. **Automazioni e script.** Controlla trigger, condizioni, template, azioni, notifiche e input dei blueprint. Sostituisci anche i riferimenti a `device_id` se l’azione punta al dispositivo ufficiale, oppure usa direttamente il nuovo `entity_id`. Esegui una prova reversibile e controlla la traccia dell’automazione.
3. **Scene.** Ricrea la parte riferita a Smarther con l’entità Enhanced e verifica che gli stati richiamati siano supportati nella stagione attiva.
4. **Assistenti vocali.** Esponi l’entità Enhanced compatibile, ricrea gli alias e verifica una richiesta per volta. In Alexa controlla eventuali duplicati della skill del produttore e prova modo, temperatura, routine e risposta fisica prima di cambiare l’esposizione definitiva. [Procedura Alexa](compatibilita-alexa.md), [esposizione delle entità](https://www.home-assistant.io/voice_control/voice_remote_expose_devices), [alias](https://www.home-assistant.io/voice_control/aliases).

Mantieni ID e cronologia distinti. Lo storico ufficiale rimane legato all’entità originaria secondo la conservazione di Recorder. Lo storico Enhanced continua con l’ID Enhanced esistente. Leggi i due storici separatamente quando confronti periodi prima e dopo lo spostamento. Se rinomini un `entity_id`, verifica i riferimenti al vecchio ID in dashboard, automazioni, scene, script e assistenti vocali. Riutilizzare il vecchio ID per l’altra integrazione non offre una migrazione affidabile fra le due cronologie. Per cambiare soltanto l’etichetta visualizzata, modifica il nome nelle impostazioni dell’entità.

## Disabilitare e ripristinare

1. Se Netatmo Sync Fix è già sospeso, verifica che Enhanced funzioni nella configurazione attuale. Altrimenti sospendi Sync Fix con la procedura prevista dalla tua installazione e verifica un nuovo push, un comando e un polling Enhanced.
2. Per disabilitare **Netatmo** ufficiale, verifica che ogni altro dispositivo e automazione che ne dipende abbia ancora un percorso operativo. Lascia attiva la voce ufficiale se serve ancora a telecamere, sensori o funzioni che restano lì. Procedi solo con contesti OAuth e registrazioni distinti. L’integrazione ufficiale può cancellare le registrazioni dell’app allo scaricamento della voce oppure su conflitto HTTP 409. [Scaricamento in HA Core 2026.11.3](https://github.com/home-assistant/core/blob/2026.11.3/homeassistant/components/netatmo/__init__.py#L124-L131), [registrazione e cancellazione in pyatmo](https://github.com/jabesq-org/pyatmo/blob/v9.9.0/src/pyatmo/auth.py#L458-L499).
3. Disabilita la voce ufficiale mantenendo salvata la configurazione. Verifica da Enhanced un webhook autenticato, comandi e aggiornamento periodico. Ripeti dopo un riavvio e verifica almeno una lettura riuscita dopo il normale rinnovo OAuth. Registra separatamente i passaggi osservati e quelli da ripetere. [Collaudo RC2](collaudo-1.0.0-rc.2.md).
4. In caso di problemi, riabilita prima la voce ufficiale e poi Sync Fix se era attivo prima della migrazione. Ripristina i riferimenti originali dal tuo inventario. [Rollback Marketplace](collaudo-1.0.0-rc.2.md#rollback).
