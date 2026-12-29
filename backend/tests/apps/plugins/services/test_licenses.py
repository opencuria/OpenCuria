"""License texts of vendored skills are recognized by phrases of their text."""

from __future__ import annotations

import pytest

from apps.plugins.services.licenses import LICENSE_FILES, PERMISSIVE, detect_license

BSD_CLAUSES = (
    "Redistribution and use in source and binary forms, with or without\n"
    "modification, are permitted provided that the following conditions are met:\n"
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Apache License\n  Version 2.0, January 2004\n", "Apache-2.0"),
        (
            "MIT License\n\nPermission is hereby granted, free of charge, to any",
            "MIT",
        ),
        (
            (
                "Copyright (c) 2025 Acme\n\nPermission   is hereby\ngranted, FREE of "
                "charge, to any person obtaining a copy"
            ),
            "MIT",
        ),
        (BSD_CLAUSES + "3. Neither the name of the copyright holder", "BSD-3-Clause"),
        (
            BSD_CLAUSES + "2. Redistributions in binary form must reproduce",
            "BSD-2-Clause",
        ),
        (
            (
                "ISC License\n\nPermission to use, copy, modify, and/or distribute "
                "this software for any purpose"
            ),
            "ISC",
        ),
        ("Mozilla Public License\nVersion 2.0\n", "MPL-2.0"),
        ("Creative Commons Legal Code\n\nCC0 1.0 Universal\n", "CC0-1.0"),
    ],
)
def test_permissive_licenses_are_recognized(text: str, expected: str):
    assert detect_license(text) == expected
    assert expected in PERMISSIVE


@pytest.mark.parametrize(
    "text",
    [
        "",
        "All rights reserved.",
        "MIT License\n\nDo whatever you like.",
        "GNU GENERAL PUBLIC LICENSE\nVersion 3, 29 June 2007\n",
        "Apache License\nVersion 1.1\n",
        "Mozilla Public License Version 1.1",
    ],
)
def test_other_or_partial_texts_are_unknown(text: str):
    assert detect_license(text) == ""


def test_the_permissive_set_and_license_files():
    assert set(PERMISSIVE) == {
        "Apache-2.0",
        "MIT",
        "BSD-3-Clause",
        "BSD-2-Clause",
        "ISC",
        "MPL-2.0",
        "CC0-1.0",
    }
    assert LICENSE_FILES[0] == "LICENSE"
    assert "COPYING" in LICENSE_FILES
