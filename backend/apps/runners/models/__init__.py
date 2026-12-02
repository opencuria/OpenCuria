"""Runner app models, one module per aggregate.

The modules are imported here so Django registers their models.
"""

from . import images, inventory, runners, workspaces  # noqa: F401 -- registers the models
