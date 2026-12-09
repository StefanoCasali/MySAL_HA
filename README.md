# MySAL per Home Assistant

Integrazione non ufficiale che legge i consumi d'acqua dal portale
[MySAL](https://utenti.sal.lo.it/RetiVendita/Pages/StoricoConsumi.aspx) della
Società Acqua Lodigiana (SAL).

Il portale non ha un'API pubblica: l'integrazione fa login con le credenziali
del portale e legge le pagine *Storico consumi* e *Archivio bollette*, due
volte al giorno.

## Cosa crea

Un dispositivo per contratto, con questi sensori:

| Sensore | Contenuto |
|---|---|
| Lettura contatore | ultima lettura validata del contatore (m³), con data, matricola e tipo di lettura negli attributi |
| Data ultima lettura | data dell'ultima lettura validata |
| Consumo ultimo periodo reale | m³ dell'ultimo periodo con consumo *Reale* |
| Consumo periodo corrente | m³ del periodo più recente, di solito *Stimata* (il tipo è negli attributi) |
| Costo medio acqua | €/m³ delle bollette dell'ultimo anno fatturato (vedi sotto) |
| Importo ultima bolletta | € dell'ultima bolletta, con numero, date, mesi fatturati e pagamento negli attributi |
| Stato bollette | `pagate`, `da_pagare` o `scaduta`; negli attributi l'elenco delle bollette da pagare con importo e scadenza |
| Importo da pagare | € totali delle bollette non ancora pagate (0 se è tutto pagato) |
| Scadenza pagamento | data di scadenza della prossima bolletta da pagare (vuoto se non ce ne sono) |
| Saldo contabile | il saldo che il portale mostra nel Cruscotto |

e due **statistiche esterne**:

- `mysal:consumo_acqua_<contratto>`: i consumi periodo per periodo (m³);
- `mysal:costo_acqua_<contratto>`: il costo degli stessi periodi (€).

Al primo avvio vengono importati gli ultimi 36 mesi. A ogni aggiornamento
si riscrivono gli ultimi 24, così i valori che il portale corregge vengono
corretti anche nelle statistiche.

### Consumi stimati

SAL legge il contatore ogni qualche mese e nel frattempo stima i consumi.
Di serie nelle statistiche entrano solo i consumi *reali*, e i mesi dopo
l'ultima lettura restano a zero. Con l'opzione **Includi i consumi stimati**
(*Impostazioni → Dispositivi e servizi → MySAL → Configura*) entrano anche le
stime, che vengono sostituite dai consumi reali quando arriva la lettura:
il grafico di quei mesi cambia, anche di parecchio se la stima era lontana dal
consumo vero. I costi stimati usano il costo medio e si riallineano alla
bolletta quando arriva. Spegnendo l'opzione le stime già scritte tornano a
zero.

### Dashboard Energia

In **Impostazioni → Dashboard → Energia → Consumo d'acqua** aggiungi una
sorgente d'acqua e scegli:

- come consumo, la statistica **Consumo acqua SAL …**
  (`mysal:consumo_acqua_<contratto>`);
- come costo, *Usa un'entità che traccia i costi totali* e la statistica
  **Costo acqua SAL …** (`mysal:costo_acqua_<contratto>`).

In alternativa al consumo si può usare il sensore *Lettura contatore*, ma il
consumo comparirebbe tutto nel giorno in cui arriva una lettura nuova e senza
lo storico precedente. Non vanno aggiunti tutti e due, altrimenti i consumi
vengono contati due volte.

### Avviso per una nuova bolletta

Lo stato viene dai contatori *In scadenza* e *Scaduti* del Cruscotto del
portale; importi e scadenze dalle due liste corrispondenti. Una bolletta
diventa `scaduta` anche quando la sua scadenza è passata e il portale non
l'ha ancora spostata fra le scadute. Esempio di automazione:

```yaml
triggers:
  - trigger: state
    entity_id: sensor.contratto_acqua_<contratto>_stato_bollette
    to: da_pagare
actions:
  - action: notify.notify
    data:
      title: Nuova bolletta SAL
      message: >
        {{ states('sensor.contratto_acqua_<contratto>_importo_da_pagare') }} €
        entro il {{ states('sensor.contratto_acqua_<contratto>_scadenza_pagamento') }}
```

### Come si calcola il costo

Il portale non mostra la tariffa al m³, ma per ogni bolletta riporta
l'importo e l'ultimo mese di consumi fatturato. Una bolletta fattura i mesi
dopo la bolletta precedente, fino al proprio: dividendo l'importo per i m³ di
quei mesi si ottiene il costo al m³ di quella bolletta, con quote fisse,
fognatura, depurazione e IVA comprese.

- *Costo medio acqua* è la somma delle bollette che coprono gli ultimi 12 mesi
  fatturati divisa per i m³ consumati in quei mesi.
- Nella statistica dei costi ogni periodo prende il prezzo della bolletta che
  lo fattura, quindi il totale torna con le bollette. I periodi non ancora
  fatturati, e quelli più vecchi della prima bolletta di cui si conosce
  l'inizio, usano il costo medio. Il valore importato non cambia più quando
  la bolletta arriva.

### Limiti

- SAL legge il contatore ogni qualche mese: senza l'opzione dei consumi
  stimati i dati della dashboard arrivano in ritardo rispetto al consumo,
  con l'opzione arrivano subito ma cambiano alla lettura successiva.
- Ogni periodo finisce nella statistica come un solo valore alla mezzanotte
  del suo primo giorno: la vista per mese è corretta, quella per giorno mostra
  un picco a inizio periodo.
- Le API orarie e giornaliere del portale servono solo ai contatori in
  telelettura; non sono usate.
- Con più contratti sullo stesso account viene letto solo quello che il
  portale propone per primo.
- Gli importi delle bollette sono arrotondati all'euro e possono contenere
  conguagli: il costo di una singola bolletta varia molto, quello medio è più
  stabile.

## Installazione

[![Apri la tua istanza di Home Assistant e mostra il repository in HACS.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=StefanoCasali&repository=MySAL_HA&category=integration)

Con HACS: il pulsante qui sopra apre il repository in HACS, da dove si
scarica l'integrazione. A mano: *HACS → Repository personalizzati* →
`https://github.com/StefanoCasali/MySAL_HA`, categoria *Integrazione*. In
alternativa copia `custom_components/mysal` nella cartella
`config/custom_components` di Home Assistant.

Riavvia Home Assistant, poi aggiungi l'integrazione e inserisci username e
password del portale:

[![Apri la tua istanza di Home Assistant e avvia la configurazione di MySAL.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=mysal)

oppure *Impostazioni → Dispositivi e servizi → Aggiungi integrazione → MySAL*.

### Icona

L'icona e il logo dell'integrazione stanno in `custom_components/mysal/brand/`
e Home Assistant li mostra dalla versione 2026.3; con versioni precedenti
l'integrazione funziona lo stesso, senza icona. Il logo è quello di SAL -
Società Acqua Lodigiana, preso dal portale utenti, ed è un suo marchio:
questa integrazione non è ufficiale né approvata da SAL.

## Sviluppo

```
python -m venv .venv
.venv\Scripts\python -m pip install aiohttp pytest
.venv\Scripts\python -m pytest tests
.venv\Scripts\python tools\prova_portale.py      # prova dal vivo, chiede le credenziali
```

## Licenza

MIT, vedi [LICENSE](LICENSE).
