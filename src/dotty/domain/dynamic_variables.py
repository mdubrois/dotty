"""Parsing and substitution of ``${...}`` dynamic variables."""

from __future__ import annotations

# system imports
import re
from collections.abc import Callable, Iterator, Mapping

# local imports
from dotty.domain.cook_key import canonical_json
from dotty.domain.errors import DynamicVariableError
from dotty.domain.messages import Json

_DYNAMIC_VARIABLE = re.compile(r"\$\$\{|\$\{([^{}]*)\}")
_NAME = re.compile(r"(CONTEXT_OPTIONS|ENV_VAR)\.([A-Za-z_][A-Za-z0-9_]*)\Z")
_SECRET_NAME = re.compile(r"_(KEY|TOKEN|SECRET|PASSWORD)\Z", re.IGNORECASE)


def is_secret_name(name: str) -> bool:
    """Tell whether an environment variable looks like it holds a secret."""
    return bool(_SECRET_NAME.search(name))


def _parse(expression: str) -> tuple[str, str]:
    match = _NAME.match(expression)
    if match is None:
        raise DynamicVariableError(
            f"Unknown dynamic variable ${{{expression}}}. Use CONTEXT_OPTIONS.name "
            "or ENV_VAR.NAME, or write $${ for a literal ${."
        )
    return match.group(1), match.group(2)


def find_dynamic_variables(value: Json) -> Iterator[tuple[str, str]]:
    """Yield the namespace and name of every dynamic variable in a value.

    :param value: A JSON value, searched at any depth.
    :raises DynamicVariableError: If a dynamic variable is malformed.
    """
    if isinstance(value, str):
        for match in _DYNAMIC_VARIABLE.finditer(value):
            if match.group(1) is not None:
                yield _parse(match.group(1))
    elif isinstance(value, dict):
        for item in value.values():
            yield from find_dynamic_variables(item)
    elif isinstance(value, list | tuple):
        for item in value:
            yield from find_dynamic_variables(item)


def has_dynamic_variable(value: Json) -> bool:
    """Tell whether a value contains ``${`` in any string, at any depth."""
    if isinstance(value, str):
        return "${" in value
    if isinstance(value, dict):
        return any(
            has_dynamic_variable(k) or has_dynamic_variable(v) for k, v in value.items()
        )
    if isinstance(value, list | tuple):
        return any(has_dynamic_variable(item) for item in value)
    return False


def secret_variable(value: Json) -> str | None:
    """Return the variable named by a secret literal.

    :param value: The literal of a ``secret`` port.
    :returns: The name if the literal is exactly one ``ENV_VAR`` dynamic variable,
        else None.
    """
    if not isinstance(value, str):
        return None
    match = _DYNAMIC_VARIABLE.fullmatch(value)
    if match is None or match.group(1) is None:
        return None
    name = _NAME.match(match.group(1))
    return name.group(2) if name and name.group(1) == "ENV_VAR" else None


def _look_up(
    expression: str,
    context_options: Mapping[str, Json],
    read_env: Callable[[str], str | None] | None,
) -> Json:
    """Return the value of a dynamic variable.

    :raises DynamicVariableError: If its name is unknown.
    """
    space, name = _parse(expression)
    if space == "CONTEXT_OPTIONS":
        if name not in context_options:
            raise DynamicVariableError(
                f"Context option {name!r} is not set. Pass it to the run "
                "or add it to context_options in the graph."
            )
        return context_options[name]
    if read_env is None:
        return f"${{{expression}}}"
    found = read_env(name)
    if found is None:
        raise DynamicVariableError(
            f"Environment variable {name} is not set. Set it before cooking."
        )
    return found


def substitute(
    value: Json,
    context_options: Mapping[str, Json],
    read_env: Callable[[str], str | None] | None,
) -> Json:
    """Replace every dynamic variable of an authored value.

    :param value: The value. Lists and dictionaries are searched too.
    :param context_options: Context options of the run.
    :param read_env: Reads a variable, or None to leave ``ENV_VAR`` as it is.
    :returns: A new value. Text that was inserted is not searched again.
    :raises DynamicVariableError: If a name is unknown.
    """
    if isinstance(value, dict):
        return {
            key: substitute(item, context_options, read_env)
            for key, item in value.items()
        }
    if isinstance(value, list | tuple):
        return [substitute(item, context_options, read_env) for item in value]
    if not isinstance(value, str):
        return value
    whole = _DYNAMIC_VARIABLE.fullmatch(value)
    if whole is not None and whole.group(1) is not None:
        return _look_up(whole.group(1), context_options, read_env)

    def replace(match: re.Match[str]) -> str:
        if match.group(1) is None:
            return "${"
        found = _look_up(match.group(1), context_options, read_env)
        return found if isinstance(found, str) else canonical_json(found)

    return _DYNAMIC_VARIABLE.sub(replace, value)
