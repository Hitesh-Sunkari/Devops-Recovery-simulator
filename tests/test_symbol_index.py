"""
Unit tests for SymbolIndex.
"""
from __future__ import annotations

import tempfile
import time
from pathlib import Path
import pytest

from src.code_intelligence.symbol_index import SymbolIndex
from src.code_intelligence.models import SymbolInfo


def test_symbol_index_empty():
    idx = SymbolIndex()
    assert not idx.is_built
    assert idx.symbol_count == 0
    assert idx.find_symbol("NonExistent") == []
    assert idx.find_symbols("NonExistent") == []
    assert idx.get_file_symbols("any.py") == []


def test_symbol_index_build_on_temp_dir():
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        module1 = tmp_path / "module_a.py"
        module1.write_text(
            "import os\n"
            "from math import sqrt\n\n"
            "class Alpha:\n"
            "    '''Alpha docstring'''\n"
            "    def method_one(self, x: int) -> int:\n"
            "        return x + 1\n\n"
            "def standalone_func(a, b=2):\n"
            "    return a * b\n",
            encoding="utf-8",
        )

        idx = SymbolIndex()
        idx.build(tmpdir)
        assert idx.is_built
        assert idx.symbol_count > 0

        # Exact lookup
        alpha_syms = idx.find_symbol("Alpha")
        assert len(alpha_syms) == 1
        assert alpha_syms[0].kind == "class"
        assert alpha_syms[0].source == "local"
        assert "Alpha docstring" in (alpha_syms[0].docstring or "")

        # Method lookup
        meth_syms = idx.find_symbol("method_one")
        assert len(meth_syms) == 1
        assert meth_syms[0].kind == "method"
        assert meth_syms[0].parent == "Alpha"

        # Function lookup
        func_syms = idx.find_symbol("standalone_func")
        assert len(func_syms) == 1
        assert func_syms[0].kind == "function"

        # Substring search with kind filter
        func_matches = idx.find_symbols("func", kind="function")
        assert len(func_matches) == 1
        assert func_matches[0].name == "standalone_func"

        # Invalidation
        rel_path = "module_a.py"
        idx.invalidate(rel_path)
        assert idx.find_symbol("Alpha") == []


def test_symbol_index_staleness():
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        f = tmp_path / "sample.py"
        f.write_text("x = 1\n", encoding="utf-8")

        idx = SymbolIndex()
        idx.build(tmpdir)
        assert not idx.is_stale(str(f))

        time.sleep(0.05)
        f.write_text("x = 2\n", encoding="utf-8")
        assert idx.is_stale(str(f))
