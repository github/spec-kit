"""Pin project-local implementations throughout command and skill rendering."""

from __future__ import annotations

import inspect
from functools import wraps


def _root_getter(handler):
    """Return a function that finds the project root in a call to *handler*."""
    signature = inspect.signature(handler)

    def get(args, kwargs):
        values = signature.bind(*args, **kwargs).arguments
        # An omitted or None ``project_root`` means the object's own project.
        return values.get("project_root") or values["self"].project_root

    return get


def records_outputs(handler):
    """Keep the registered-output record current for the agent files *handler* writes or removes."""
    get_root = _root_getter(handler)

    @wraps(handler)
    def invoke(*args, **kwargs):
        from ._outputs import recording_outputs, recording_root

        # A nested cleanup may be rooted elsewhere, such as at the user's home.
        if recording_root() is not None:
            return handler(*args, **kwargs)
        with recording_outputs(get_root(args, kwargs)):
            return handler(*args, **kwargs)

    return invoke


def project_registration(handler):
    get_root = _root_getter(handler)

    @wraps(handler)
    def invoke(*args, **kwargs):
        from ._outputs import recording_outputs
        from .installer import project_integrations

        root = get_root(args, kwargs)
        with project_integrations(root), recording_outputs(root):
            return handler(*args, **kwargs)

    return invoke
