# Netatmo Enhanced 1.0.0-rc.4

Release candidate per BTicino Smarther BNS su Home Assistant.

- Corregge il blocco preliminare del Boost da Antigelo locale quando Netatmo lascia sconosciuta la raggiungibilità e le API confermano uno stato coerente.
- Mantiene il passaggio Programma → Boost con due conferme, la cache riservata alla raggiungibilità esplicita e il blocco di scritture verso un dispositivo irraggiungibile.
- Aggiunge alla cronologia diagnostica la raggiungibilità osservata e la fase e il motivo di un blocco.

La riproduzione è verificata con dati sintetici. Il valore effettivo di `reachable` nelle prove RC3 e l’esito della sequenza sullo Smarther restano da accertare. Aggiorna dal Marketplace abilitando **Pre-release** e mantieni la voce Enhanced esistente. Per il rollback seleziona `v1.0.0-rc.3`. [Collaudo RC4 e rollback](collaudo-1.0.0-rc.4.md).
