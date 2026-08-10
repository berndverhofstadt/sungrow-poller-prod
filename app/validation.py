from math import isfinite


def is_meter_dependent_register(register):
    note = (register.note or "").lower()
    return "requires inverter's own meter" in note or "requires inverter\'s own meter" in note


def register_slug(name):
    import re

    value = name.lower()
    value = re.sub(r"[^a-z0-9]+", "_", value)
    value = re.sub(r"_+", "_", value).strip("_")
    return value


def validate_value(register, value):
    if value is None:
        return False
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return False
    if not isfinite(numeric):
        return False

    lower_name = register.name.lower()
    unit = register.unit.lower()

    if "soc" in lower_name or "state of charge" in lower_name:
        return 0.0 <= numeric <= 100.0
    if "self-consumption" in lower_name and "%" in unit:
        return 0.0 <= numeric <= 100.0
    if "temperature" in lower_name:
        return -50.0 <= numeric <= 120.0
    if "frequency" in lower_name:
        return 40.0 <= numeric <= 80.0
    if "power factor" in lower_name:
        return -1.5 <= numeric <= 1.5
    if "voltage" in lower_name:
        return 0.0 <= numeric <= 1000.0
    if "current" in lower_name:
        if register.signed:
            return -500.0 <= numeric <= 500.0
        return 0.0 <= numeric <= 500.0
    if "energy" in lower_name:
        return numeric >= 0.0
    if "power" in lower_name:
        if "production" in lower_name or "pv" in lower_name or "dc" in lower_name:
            return numeric >= 0.0
        if "battery" in lower_name and numeric > 200000:
            return False
        if "load" in lower_name and numeric < -20000:
            return False
        if "export" in lower_name and numeric > 300000:
            return False
        if "grid" in lower_name and abs(numeric) > 200000:
            return False
    return True
