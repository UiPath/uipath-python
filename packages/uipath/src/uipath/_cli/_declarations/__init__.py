"""The project's resource declarations file, ``uipath_resources.py``, and what derives from it.

A coded project declares the platform resources it uses as attributes of a
``ProjectResources`` class in ``uipath_resources.py`` (see
``uipath.resources``). The ``uipath resources`` commands read and edit that
file as text, never importing it, and ``uipath resources generate-bindings``, ``pack``
and ``push`` derive the project's ``bindings.json`` from it.

- ``_model``: a declaration as the commands see it, and its binding key.
- ``_parser``: the literal-only ``ast`` reader, with a diagnostic per call it skips.
- ``_editor``: adds and removes declarations in the file's text.
- ``_bindings``: derives ``bindings.json`` over the hand-written entries.
- ``_project``: where the files live.
"""
