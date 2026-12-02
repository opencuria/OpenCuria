"""Repository rules: checks that span every language of the repository.

Run them with ``python3 -m pytest scripts/repo_rules -q``. Each rule module is
stdlib-only; ``tests/test_repository.py`` applies all of them to the files git
tracks.
"""
