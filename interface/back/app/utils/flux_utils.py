from typing import Iterable


def escape_flux_string(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def make_equals_filter(column: str, values: Iterable[str]) -> str:
    clean_values = [v for v in values if str(v).strip()]
    if not clean_values:
        return ""

    predicates = [f'r["{column}"] == "{escape_flux_string(str(v))}"' for v in clean_values]
    return " or ".join(predicates)
