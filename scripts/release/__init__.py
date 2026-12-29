"""Releases of OpenCuria: versions, files, signatures, images and pointers.

CI runs the commands of ``__main__.py`` from ``scripts/`` (``python3 -m release``);
the logic is here, the workflows only call it. Standard library only; git, gh,
docker (buildx) and openssl are the programs it starts (``tools.py``).

The number of a release is claimed by a draft before its images are built
(``claim.py``); only when every image and test is done does one job complete the
draft, publish it and move the image tags and the channel's pointer
(``publish.py``). Every step can be repeated: running the job again finishes an
interrupted release and never changes a finished one.
"""
