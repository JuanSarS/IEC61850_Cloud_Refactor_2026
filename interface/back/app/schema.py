PROJECT_SCHEMA = {
    "Measurements": {
        "tags": ["MeasurePoint"],
        "fields": [
            "V_PhaseA",
            "V_PhaseB",
            "V_PhaseC",
            "I_PhaseA",
            "I_PhaseB",
            "I_PhaseC",
            "latency_ms",
        ],
    },
    "ClarkeMeasurements": {
        "tags": ["MeasurePoint"],
        "fields": [
            "alpha_v",
            "beta_v",
            "zero_v",
            "alpha_i",
            "beta_i",
            "zero_i",
            "latency_ms",
        ],
    },
    "HarmonicEstimation": {
        "tags": ["MeasurePoint", "signal", "order"],
        "fields": ["order_num", "amplitude", "latency_ms"],
    },
    "Harmonics": {
        "tags": ["MeasurePoint", "signal", "phase", "order"],
        "fields": ["order_num", "amplitude", "phase_deg", "THD_percent", "latency_ms"],
    },
    "latency": {
        "tags": ["topic", "consumer"],
        "fields": ["latency_ms"],
    },
    "throughput": {
        "tags": ["topic", "consumer"],
        "fields": ["messages_per_sec", "samples_per_sec", "samples_persisted_per_sec"],
    },
}


DEFAULT_VIEWS = {
    "Measurements": {
        "default_fields": [
            "V_PhaseA",
            "V_PhaseB",
            "V_PhaseC",
            "I_PhaseA",
            "I_PhaseB",
            "I_PhaseC",
        ],
        "groups": {
            "Voltages": ["V_PhaseA", "V_PhaseB", "V_PhaseC"],
            "Currents": ["I_PhaseA", "I_PhaseB", "I_PhaseC"],
            "Latency": ["latency_ms"],
        },
    },
    "ClarkeMeasurements": {
        "default_fields": ["alpha_v", "beta_v", "zero_v", "alpha_i", "beta_i", "zero_i"],
        "groups": {
            "Clarke Voltages": ["alpha_v", "beta_v", "zero_v"],
            "Clarke Currents": ["alpha_i", "beta_i", "zero_i"],
            "Latency": ["latency_ms"],
        },
    },
    "HarmonicEstimation": {
        "default_fields": ["amplitude"],
        "groups": {
            "Amplitude": ["amplitude"],
            "Order": ["order_num"],
            "Latency": ["latency_ms"],
        },
    },
    "Harmonics": {
        "default_fields": ["amplitude"],
        "groups": {
            "Amplitude": ["amplitude"],
            "Phase": ["phase_deg"],
            "THD": ["THD_percent"],
            "Order": ["order_num"],
            "Latency": ["latency_ms"],
        },
    },
    "latency": {
        "default_fields": ["latency_ms"],
        "groups": {"Latency": ["latency_ms"]},
    },
    "throughput": {
        "default_fields": ["messages_per_sec", "samples_per_sec", "samples_persisted_per_sec"],
        "groups": {"Throughput": ["messages_per_sec", "samples_per_sec", "samples_persisted_per_sec"]},
    },
}
