"""Antibody (IHC) tissue to bulk MS tissue mapping.

Run from the repository root:
    uv run --python 3.12 --with duckdb --with pytest pytest protein-atlas/tests -q

The first test uses a toy database and needs no download. The second runs on the local
snapshot (skipped if there is none) and checks the count Weiss et al. report: "Small
intestine" (IHC) maps to both ileum and jejunum (MS), giving 18 matched IHC tissues that
cover 19 of the 20 MS tissues. Blood vessel has no IHC counterpart.
"""
from __future__ import annotations

import sys
from pathlib import Path

import duckdb
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import hpa  # noqa: E402


def test_mapping_on_toy_tables():
    db = duckdb.connect()
    db.execute('create table normal_ihc_data (Gene varchar, Tissue varchar)')
    db.execute("insert into normal_ihc_data values ('g1','Liver'), ('g1','Small intestine'), "
               "('g1','Duodenum'), ('g1','Testis')")
    db.execute('create table ms_tissue_tissues (Tissue varchar, Organ varchar)')
    db.execute("insert into ms_tissue_tissues values ('liver','x'), ('ileum','x'), ('jejunum','x'), "
               "('duodenum','x'), ('blood vessel','x')")
    hpa.add_ihc_ms_view(db)
    pairs = set(db.execute("select ihc_tissue, ms_tissue from ihc_ms_tissue").fetchall())
    assert pairs == {("liver", "liver"), ("duodenum", "duodenum"),
                     ("small intestine", "ileum"), ("small intestine", "jejunum")}


def _snapshot() -> Path | None:
    cur = hpa.ROOT / "CURRENT"
    if not cur.exists():
        return None
    p = hpa.ROOT / cur.read_text().strip() / "hpa.duckdb"
    return p if p.exists() else None


@pytest.mark.skipif(_snapshot() is None, reason="no local snapshot; run hpa_snapshot.py first")
def test_snapshot_has_18_matched_ihc_tissues():
    db = hpa.connect()
    n_ihc, n_ms = db.execute(
        "select count(distinct ihc_tissue), count(distinct ms_tissue) from ihc_ms_tissue").fetchone()
    assert n_ihc == 18, f"expected 18 IHC tissues matched to bulk MS, got {n_ihc}"
    assert n_ms == 19, f"expected 19 MS tissues covered, got {n_ms}"
    unmatched = {r[0] for r in db.execute(
        "select Tissue from ms_tissue_tissues where Tissue not in (select ms_tissue from ihc_ms_tissue)").fetchall()}
    assert unmatched == {"blood vessel"}
