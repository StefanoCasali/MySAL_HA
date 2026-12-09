"""Costanti dell'integrazione MySAL."""

from datetime import timedelta

DOMAIN = "mysal"
MANUFACTURER = "SAL - Società Acqua Lodigiana"

# Il portale aggiorna i dati al più una volta al giorno: due letture bastano.
UPDATE_INTERVAL = timedelta(hours=12)

# Al primo avvio si importa tutto lo storico disponibile. Poi bastano 24 mesi:
# il costo medio è calcolato sulle bollette dell'ultimo anno fatturato, che
# finisce qualche mese fa, e servono i consumi di tutti quei mesi.
FIRST_IMPORT_MONTHS = 36
REGULAR_MONTHS = 24

# Mesi di bollette su cui si calcola il costo medio al m³.
COST_MONTHS = 12

# Opzione: importare anche i consumi stimati, poi corretti quando arriva la lettura.
CONF_INCLUDE_ESTIMATED = "include_estimated"
DEFAULT_INCLUDE_ESTIMATED = False


def statistic_id(contract: str) -> str:
    """Id della statistica esterna con i consumi reali del contratto (m³)."""
    return f"{DOMAIN}:consumo_acqua_{contract}"


def cost_statistic_id(contract: str) -> str:
    """Id della statistica esterna con il costo dei consumi reali (€)."""
    return f"{DOMAIN}:costo_acqua_{contract}"
