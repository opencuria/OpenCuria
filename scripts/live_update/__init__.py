"""The update under load: a real installation gets a new release while it works.

``sudo python3 -m live_update --throwaway`` from ``scripts/``, on a machine that is
thrown away afterwards: Ubuntu 24.04 with Docker and ``/dev/kvm``, as CI's machines are.
It builds two releases of this checkout, installs the older one with its installer,
lets agents, terminals and clients work in a real virtual machine, updates as an admin
does and compares what the users have with what they should have. Then it breaks things.

Real are the installer, the images, the runner, the virtual machine and the agent
programs (native engine, Claude CLI, Codex app server). Only the model is a stand-in
(``model/``): it says and does what the prompt tells it to.

Standard library only; docker, git, openssl and ip are the programs it starts.
"""
