# Netatmo Enhanced 0.6.0

Pre-release di manutenzione per BTicino Smarther BNS su Home Assistant.

- Recupero limitato delle letture API dopo errori temporanei. Una scrittura con esito incerto viene verificata prima di un eventuale secondo invio, riservato ai comandi idonei.
- Meno letture preliminari per i comandi Cloud Push quando la registrazione è verificata e lo stato recente è affidabile. Polling di riserva ogni 10 minuti.
- Aggiornamento diretto di **Spento** in raffrescamento, con setpoint e scadenza vuoti quando comunicato dal termostato. Con **Auto** il setpoint torna disponibile alla conferma.
- Nuovi dati diagnostici per distinguere il recupero API, le verifiche dei comandi e le sessioni di misura.
- Icona e logotipo **Quadrante** per Home Assistant e Marketplace.

Aggiorna dal Marketplace abilitando **Pre-release** nella scheda Netatmo Enhanced e riavvia mantenendo la voce esistente. Il collaudo della 0.6.0 sull’impianto parte dopo l’installazione. La procedura comprende la verifica di indipendenza da Netatmo Sync Fix e Netatmo ufficiale e il rollback alla 0.5.0. [Guida di collaudo](collaudo-0.6.0.md).
