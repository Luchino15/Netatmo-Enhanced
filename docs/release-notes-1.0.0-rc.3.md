# Netatmo Enhanced 1.0.0-rc.3

Release candidate per BTicino Smarther BNS su Home Assistant.

- Da Antigelo locale in riscaldamento, con la casa già in Programmazione, ripristina `home` nella stanza e ne attende la conferma prima di avviare Boost. Lo stato globale della casa è preservato.
- La cronologia registra entrambe le fasi in un’operazione e distingue conferme e risultato parziale. La rimozione definitiva di una voce elimina il suo archivio diagnostico.
- Le due transizioni sono già state verificate separatamente con RC2 sul dispositivo. Il collaudo della nuova sequenza automatica e il riavvio completo con persistenza attiva restano da eseguire.

Aggiorna dal Marketplace abilitando **Pre-release** e mantieni la voce Enhanced esistente. Per tornare alla versione precedente, seleziona `v1.0.0-rc.2` nel menu versioni. [Collaudo RC3 e rollback](collaudo-1.0.0-rc.3.md), [compatibilità Alexa](compatibilita-alexa.md).
