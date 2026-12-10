"""Pure status formatting shared by arbitrary measurement sources and the UI."""

def display_source_state(state):
    for source, label in (('Warte auf Daten', 'Waiting for data'),
                          ('Datenlücke', 'Data gap'), ('Keine Daten', 'No data'),
                          ('Verbinden', 'Connecting'), ('Bereit', 'Ready'),
                          ('Gestoppt', 'Stopped'), ('Gespeichert', 'Saved'),
                          ('Aufnahme', 'Recording'), ('Läuft', 'Running'), ('Fehler', 'Error')):
        if state.startswith(source):
            return label + state[len(source):]
    return state


def source_indicator(report, busy):
    state = display_source_state(report['state'])
    error = report['error']
    missing = report['missing']
    dropped = report['dropped']
    details = f'Missing values: {missing}\nDropped samples: {dropped}' if missing or dropped else ''
    if error:
        return state, error, '#ff7a7a'
    if not busy and (missing or dropped):
        return 'Data gap · incomplete', details, '#edb55e'
    if not busy:
        state = 'Saved' if report['rows'] else 'Test passed' if report['samples'] else 'No data'
    warning = state.startswith('Data gap') or state in {'No data', 'Waiting for data'}
    return state, details, '#73d6a0' if report['samples'] and not warning else '#edb55e'


def display_script_name(name):
    return {'Demo-Kraft (Simulation)': 'Demo force (simulation)',
            'Zugkraft (Software-Sync)': 'Tensile force (software sync)'}.get(name, name)


def format_values(values):
    values = values or {}
    if values.get("force_N") is not None and values.get("sensor_raw") is not None:
        return f"Force: {values['force_N']:.3f} N · Raw: {values['sensor_raw']:.3f}"
    return " · ".join(f"{key}: {value:.3f}" if value is not None else f"{key}: —"
                      for key, value in values.items()) or "—"


def synchronization_status(sync_mode, report):
    if report.get("error"):
        return "Error · open details"
    values = report.get("values") or {}
    if sync_mode == "atracsys_timestamp_correlated_v1":
        if not values:
            return "Waiting for camera EIO"
        age = values.get("adc_age_at_exposure_us")
        delta = f"{age:.0f} µs" if age is not None else "—"
        calibration = "calibrated" if values.get("calibrated") else "raw"
        return f"EIO active · Δ {delta} · {calibration}"
    if sync_mode == "best_effort_host_time_v1":
        if not values:
            return "Waiting for sensor data"
        delta = values.get("sensor_to_tracker_ms")
        offset = f" · Δ {delta:+.2f} ms" if delta is not None else ""
        reused = " · reused" if values.get("sensor_reused") else ""
        return f"Software{offset}{reused}"
    return "Simulation" if sync_mode == "simulation" else "Unsynchronized"
