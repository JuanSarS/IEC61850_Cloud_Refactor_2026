from typing import Iterable


def escape_flux_string(value: str) -> str:
    slash = chr(92)
    return (value.replace(slash, slash * 2).replace('"', slash + '"')
            .replace('$' + '{', slash + 'x24{').replace(chr(10), slash + 'n')
            .replace(chr(13), slash + 'r').replace(chr(9), slash + 't'))



def make_equals_filter(column: str, values: Iterable[str]) -> str:
    clean_values = [v for v in values if str(v).strip()]
    if not clean_values:
        return ""

    predicates = [f'r["{column}"] == "{escape_flux_string(str(v))}"' for v in clean_values]
    return " or ".join(predicates)
