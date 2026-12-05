"""Child environment for command context delivery."""

import os

ADDITIONAL_CONTEXT_ENV = "SPECKIT_ADDITIONAL_CONTEXT"


def dispatch_environment(additional_context: str | None) -> dict[str, str]:
    """Copy the environment without inheriting another dispatch's context."""
    env = dict(os.environ)
    for key in list(env):
        if key == ADDITIONAL_CONTEXT_ENV or (
            os.name == "nt" and key.upper() == ADDITIONAL_CONTEXT_ENV
        ):
            del env[key]
    if additional_context:
        env[ADDITIONAL_CONTEXT_ENV] = additional_context
    return env
