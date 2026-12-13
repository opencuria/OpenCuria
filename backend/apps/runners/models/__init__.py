"""Runner app models, one module per aggregate.

Django registers models when ``apps.runners.models`` is imported, so this
package imports every model module. Code imports models from their module.
"""

from . import images, inventory, runners, workspaces

__all__ = ["images", "inventory", "runners", "workspaces"]
