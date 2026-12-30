# Copyright (C) 2026 Breezy Developers
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 2 of the License, or
# (at your option) any later version.

"""Tests for ignore_merge."""


def test_suite():
    from breezy.tests import TestLoader

    test_module_names = [
        "test_ignore_merge",
    ]
    loader = TestLoader()
    return loader.loadTestsFromModuleNames(
        ["breezy.plugins.ignore_merge.tests." + name for name in test_module_names]
    )
