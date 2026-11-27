from datetime import datetime
from zoneinfo import ZoneInfo
from influxdb_client import Point
import pytz
from common import parse_timestamp, run_consumer

tz = pytz.timezone("America/Bogota")

def process_storage(value,latency_ms):
    timeStamp = parse_timestamp(value["timeStamp"])
    measure = value["MeasurePoint"]

     # Extraer voltajes y corrientes
    va, vb, vc = value["voltages"]
    ia, ib, ic = value["currents"]
    
    return (
        Point("Measurements")
        .tag("MeasurePoint", measure)
        # Campos de voltaje
        .field("V_PhaseA", float(va))
        .field("V_PhaseB", float(vb))
        .field("V_PhaseC", float(vc))
        # Campos de corriente
        .field("I_PhaseA", float(ia))   
        .field("I_PhaseB", float(ib))
        .field("I_PhaseC", float(ic))
        .field("latency_ms", latency_ms)
        .time(timeStamp)
    )
if __name__ == "__main__":
    run_consumer("consumer", "storage", process_storage)
