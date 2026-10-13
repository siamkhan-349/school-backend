"""Turning a template body into a finished message.

Split out from the send view so the automatic per-student result mode renders
messages through the exact same code as a hand-sent one. Two renderers would be
two chances for a scanned student and a hand-picked student to be worded
differently for no reason a guardian could explain.
"""

import re

VAR_PATTERN = re.compile(r"{{\s*(\w+)\s*}}")


def derive_variables(body):
    """Every placeholder in a body, in the order they first appear, without repeats."""

    variables = []
    for match in VAR_PATTERN.findall(body or ""):
        if match not in variables:
            variables.append(match)
    return variables


def render_body(body, variables):
    """Substitute what is known and leave the rest alone.

    A placeholder with no value is kept as it stands rather than blanked, because
    a message reading ``Total /100`` looks like a mark that was lost in transit,
    while ``Total {{marks}}/100`` is visibly unfinished and can be caught before
    it is sent.
    """

    def repl(match):
        key = match.group(1)
        value = variables.get(key)
        return str(value) if value is not None else match.group(0)

    return VAR_PATTERN.sub(repl, body or "")
