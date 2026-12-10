# /// script
# requires-python = ">=3.11"
# dependencies = ["duckdb>=1.0"]
# ///
"""Query the local Human Protein Atlas snapshot (built by hpa_snapshot.py).

  uv run hpa.py info
  uv run hpa.py gene ALB                      # summary across all evidence types
  uv run hpa.py profile ZP3 --data dvp        # dvp | ms_tissue | rna_tissue | rna_cell | ihc
  uv run hpa.py enriched oocytes --data dvp   # proteins highest in one cell type / tissue
  uv run hpa.py compare cell                  # our MS vs matched single-cell RNA
  uv run hpa.py compare tissue                # our bulk MS vs RNA tissue consensus
  uv run hpa.py compare ihc                   # antibody staining vs our bulk MS (18 IHC -> 19 MS tissues)
  uv run hpa.py sql "select ... from dvp_cell_type ..."

Genes are given as symbol or ENSG id. Intensities are MS intensities as the atlas
publishes them (linear scale); missing means not detected, not absent.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import duckdb

ROOT = Path(os.environ.get("HPA_ROOT", "~/LocalData/protein_atlas")).expanduser()

# data set -> (table, column that holds the tissue / cell type, value column, unit)
SETS = {
    "dvp": ("dvp_cell_type", "Cell type", "Intensity", "MS intensity"),
    "ms_tissue": ("ms_tissue", "Tissue", "Intensity", "MS intensity"),
    "rna_tissue": ("rna_tissue_consensus", "Tissue", "nTPM", "nTPM"),
    "rna_cell": ("rna_single_cell_type", "Cell type", "nCPM", "nCPM"),
}

# Antibody (IHC) tissue -> bulk MS tissue(s), where the names differ. The atlas annotates
# staining for "Small intestine"; the bulk MS proteome has ileum and jejunum. Weiss et al.
# map it to both. All other tissues match by lower-case name. Result for HPA 25.1 and 26.0:
# 18 IHC tissues cover 19 MS tissues; only "blood vessel" has no IHC counterpart.
IHC_TO_MS = {"small intestine": ("ileum", "jejunum")}

# Version of the atlas that Weiss et al. analyzed; the snapshot is usually newer.
PAPER_HPA_VERSION = "25.1"


def add_ihc_ms_view(db: duckdb.DuckDBPyConnection) -> None:
    """Temporary view ihc_ms_tissue(ihc_tissue, ms_tissue): use it to join normal_ihc_data with ms_tissue."""
    pairs = ", ".join(f"('{i}', '{m}')" for i, ms in IHC_TO_MS.items() for m in ms)
    db.execute(f"""create or replace temp view ihc_ms_tissue as
        select distinct lower(i.Tissue) as ihc_tissue, m.Tissue as ms_tissue
        from (select distinct Tissue from normal_ihc_data) i
        join ms_tissue_tissues m on lower(m.Tissue) = lower(i.Tissue)
        union
        select v.ihc_tissue, m.Tissue
        from (values {pairs}) v(ihc_tissue, ms_tissue)
        join ms_tissue_tissues m on lower(m.Tissue) = v.ms_tissue
        where v.ihc_tissue in (select lower(Tissue) from normal_ihc_data)""")


def connect() -> duckdb.DuckDBPyConnection:
    cur = (ROOT / "CURRENT").read_text().strip()
    db = duckdb.connect(str(ROOT / cur / "hpa.duckdb"), read_only=True)
    add_ihc_ms_view(db)
    return db


def show(db, sql: str, params=None, title: str | None = None) -> None:
    rel = db.execute(sql, params or [])
    cols = [d[0] for d in rel.description]
    rows = rel.fetchall()
    if title:
        print(f"\n## {title}")
    if not rows:
        print("(no rows)")
        return
    def fmt(v):
        if v is None:
            return "—"
        if isinstance(v, float):
            return f"{v:.3g}" if (abs(v) >= 1e5 or 0 < abs(v) < 1e-2) else f"{v:,.2f}".rstrip("0").rstrip(".")
        return str(v)
    cells = [[fmt(v) for v in r] for r in rows]
    w = [min(60, max(len(c), *(len(r[i]) for r in cells))) for i, c in enumerate(cols)]
    print("  ".join(c.ljust(w[i]) for i, c in enumerate(cols)))
    for r in cells:
        print("  ".join(v[: w[i]].ljust(w[i]) for i, v in enumerate(r)))


def ensg(db, gene: str) -> tuple[str, str]:
    """Resolve a symbol, synonym or ENSG id to (ENSG, symbol)."""
    r = db.execute('select Ensembl, Gene from proteinatlas where Ensembl = ? or upper(Gene) = upper(?)',
                   [gene, gene]).fetchall()
    if not r:  # fall back to synonyms
        r = db.execute("""select Ensembl, Gene from proteinatlas
                          where list_contains(string_split(upper("Gene synonym"), ', '), upper(?))""", [gene]).fetchall()
    if not r:
        sys.exit(f"Gene not found: {gene}")
    if len(r) > 1:
        print(f"Note: {gene} matches {len(r)} genes: {', '.join(x[1] for x in r)}; using {r[0][1]}")
    return r[0]


def cmd_info(db, a) -> None:
    show(db, "select tbl, n_rows, n_cols, hpa_version, strftime(downloaded, '%d-%b-%Y') as downloaded from _meta")
    v = db.execute("select any_value(hpa_version) from _meta").fetchone()[0]
    if v != PAPER_HPA_VERSION:
        print(f"\nNote: this snapshot is HPA {v}; Weiss et al. analyzed HPA {PAPER_HPA_VERSION}. Trends hold, "
              "but exact numbers can differ from the paper. Say so when comparing with it.")


def cmd_gene(db, a) -> None:
    g, name = ensg(db, a.gene)
    show(db, """select Gene, Ensembl, Uniprot, "Gene description", Evidence, "Protein class",
                "Subcellular location", "Secretome location",
                "RNA tissue specificity", "RNA tissue specific nTPM",
                "Protein tissue specificity", "Protein tissue distribution",
                "Protein cell type specificity", "Protein cell type distribution",
                "Blood concentration - Conc. blood IM [pg/L]" as blood_immunoassay_pg_L,
                "Blood concentration - Conc. blood MS [pg/L]" as blood_ms_pg_L
                from proteinatlas where Ensembl = ?""", [g], f"{name} ({g}) — atlas summary")
    for key, top in (("dvp", 8), ("ms_tissue", 8), ("rna_tissue", 5), ("rna_cell", 5)):
        t, col, val, unit = SETS[key]
        n, k = db.execute(f'select count(*), count("{val}") from "{t}" where Gene = ?', [g]).fetchone()
        src = " (Mann lab, Weiss et al.)" if key in ("dvp", "ms_tissue") else ""
        show(db, f'select "{col}", "{val}" as "{unit}" from "{t}" where Gene = ? and "{val}" is not null '
                 f'order by "{val}" desc limit {top}', [g], f"{key}{src}: detected in {k} of {n}; top {top}")
    # Readthrough and fusion genes can carry the protein's MS signal (insulin sits under INS-IGF2).
    show(db, """select "Gene name" as related_gene, count(Intensity) as dvp_cell_types_detected,
                max(Intensity) as max_intensity from dvp_cell_type
                where "Gene name" like ? or "Gene name" like ? group by 1 having count(Intensity) > 0""",
         [f"{name}-%", f"%-{name}"], "Related readthrough genes with MS signal (check before saying 'not detected')")
    show(db, """select Reliability, Level, count(*) as n_cell_types,
                string_agg(distinct lower(Tissue), ', ' order by lower(Tissue)) as tissues
                from normal_ihc_data where Gene = ? group by Reliability, Level order by
                case Level when 'High' then 0 when 'Medium' then 1 when 'Low' then 2 else 3 end""",
         [g], "Antibody (IHC) by staining level")
    show(db, 'select Reliability, "Main location", "Additional location", "Extracellular location" '
             'from subcellular_location where Gene = ?', [g], "Subcellular location (antibody)")


def cmd_profile(db, a) -> None:
    g, name = ensg(db, a.gene)
    if a.data == "ihc":
        show(db, 'select Tissue, "Cell type", Level, Reliability from normal_ihc_data where Gene = ? '
                 "order by case Level when 'High' then 0 when 'Medium' then 1 when 'Low' then 2 else 3 end, Tissue",
             [g], f"{name}: antibody staining")
        return
    t, col, val, unit = SETS[a.data]
    # rank within the gene and share of the gene's summed signal: both are scale-free
    show(db, f"""select "{col}", "{val}" as "{unit}",
                 round(100 * "{val}" / sum("{val}") over (), 1) as pct_of_total
                 from "{t}" where Gene = ? order by "{val}" desc nulls last""", [g], f"{name}: {a.data}")


def cmd_enriched(db, a) -> None:
    t, col, val, unit = SETS[a.data]
    hit = db.execute(f'select distinct "{col}" from "{t}" where lower("{col}") = lower(?)', [a.where]).fetchall()
    if not hit:
        opts = ", ".join(r[0] for r in db.execute(f'select distinct "{col}" from "{t}" order by 1').fetchall())
        sys.exit(f"'{a.where}' not in {a.data}. Options: {opts}")
    # fold = value here / highest value anywhere else (0 elsewhere -> treated as detection-limit floor)
    show(db, f"""
        with x as (select Gene, "Gene name", "{col}" as w, coalesce("{val}", 0) as v from "{t}"),
        s as (select Gene, any_value("Gene name") as symbol,
                     max(v) filter (where lower(w) = lower(?)) as here,
                     max(v) filter (where lower(w) <> lower(?)) as best_elsewhere,
                     count(*) filter (where v > 0) as n_detected
              from x group by Gene)
        select symbol, here as "{unit}", best_elsewhere, n_detected,
               round(here / nullif(best_elsewhere, 0), 1) as fold
        from s where here > 0 and here >= ? * best_elsewhere
        order by (best_elsewhere = 0) desc, here / nullif(best_elsewhere, 0) desc, here desc limit ?""",
         [a.where, a.where, a.fold, a.top],
         f"{a.data}: highest in {hit[0][0]} (at least {a.fold}x the next; rows with best_elsewhere 0 are exclusive)")


def _spearman(db, src: str, by: str, x: str, y: str, min_n: int) -> str:
    """Spearman = Pearson correlation of ranks, computed per group in SQL."""
    return f"""
        with r as (select {by} as k,
                          rank() over (partition by {by} order by {x}) as rx,
                          rank() over (partition by {by} order by {y}) as ry
                   from ({src}))
        select k, count(*) as n, corr(rx, ry) as rho from r group by k having count(*) >= {min_n}"""


def cmd_compare_ihc(db) -> None:
    """Antibody staining against bulk MS detection, per reliability and staining level."""
    show(db, """select m.Tissue as ms_tissue, coalesce(string_agg(v.ihc_tissue, ', '), '(no IHC tissue)') as ihc_tissue
                from ms_tissue_tissues m left join ihc_ms_tissue v on v.ms_tissue = m.Tissue
                group by 1 order by (count(v.ihc_tissue) = 0) desc, 1""", title="Tissue matching (ihc_ms_tissue)")
    n_ihc, n_ms = db.execute("select count(distinct ihc_tissue), count(distinct ms_tissue) from ihc_ms_tissue").fetchone()
    print(f"\n{n_ihc} IHC tissues matched to {n_ms} MS tissues.")
    # Staining level per gene and IHC tissue = strongest call in any cell type of that tissue.
    show(db, """with ihc as (select Gene, lower(Tissue) as t, any_value(Reliability) as rel,
                        max(case Level when 'High' then 3 when 'Medium' then 2 when 'Low' then 1 else 0 end) as lvl
                        from normal_ihc_data group by 1, 2),
                j as (select i.rel, i.lvl, m.Intensity from ihc i
                      join ihc_ms_tissue v on v.ihc_tissue = i.t
                      join ms_tissue m on m.Gene = i.Gene and m.Tissue = v.ms_tissue)
                select rel as reliability,
                       case lvl when 3 then 'High' when 2 then 'Medium' when 1 then 'Low' else 'Not detected' end as ihc_level,
                       count(*) as pairs, round(100.0 * count(Intensity) / count(*), 1) as pct_ms_detected
                from j group by rel, lvl
                order by case rel when 'Enhanced' then 1 when 'Supported' then 2 when 'Approved' then 3 else 4 end, lvl desc""",
         title="Gene and tissue pairs: share detected by bulk MS, by antibody reliability and staining level")


def cmd_compare(db, a) -> None:
    if a.level == "ihc":
        cmd_compare_ihc(db)
        return
    if a.level == "cell":
        src = ('select Gene, "Cell type name" as w, Intensity as p, "Matched nCPM" as r '
               'from dvp_cell_type_group_data where Intensity is not null and "Matched nCPM" is not null')
        label = "DVP cell type groups (MS intensity) vs matched single-cell RNA (nCPM)"
    else:
        src = ('select m.Gene, m.Tissue as w, m.Intensity as p, r.nTPM as r from ms_tissue m '
               'join rna_tissue_consensus r on r.Gene = m.Gene and lower(r.Tissue) = lower(m.Tissue) '
               'where m.Intensity is not null')
        label = "bulk tissue MS intensity vs RNA tissue consensus (nTPM)"
        show(db, """select m.Tissue, (r.Tissue is not null) as has_rna_match from ms_tissue_tissues m
                    left join (select distinct Tissue from rna_tissue_consensus) r
                    on lower(r.Tissue) = lower(m.Tissue) order by 2, 1""", title="Tissue name matching")
    print(f"\n# {label}\nPairs where the protein was detected and RNA was measured. Spearman rank correlation.")
    show(db, f"select k as tissue_or_cell_type, n as n_genes, round(rho, 3) as spearman from ({_spearman(db, src, 'w', 'p', 'r', 100)}) "
             "order by rho desc", title="Across genes, within each tissue / cell type")
    per_gene = _spearman(db, src, "Gene", "p", "r", a.min_n)
    show(db, f"""select count(*) as n_genes, round(median(rho), 3) as median_spearman,
                 round(quantile_cont(rho, 0.25), 3) as q25, round(quantile_cont(rho, 0.75), 3) as q75,
                 round(100.0 * count(*) filter (where rho < 0.2) / count(*), 1) as pct_below_0_2
                 from ({per_gene}) where rho is not null""",
         title=f"Across tissues / cell types, within each gene (genes detected in at least {a.min_n})")


def cmd_sql(db, a) -> None:
    show(db, a.query)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("info")
    p = sub.add_parser("gene"); p.add_argument("gene")
    p = sub.add_parser("profile"); p.add_argument("gene"); p.add_argument("--data", default="dvp", choices=[*SETS, "ihc"])
    p = sub.add_parser("enriched"); p.add_argument("where"); p.add_argument("--data", default="dvp", choices=list(SETS))
    p.add_argument("--fold", type=float, default=5.0); p.add_argument("--top", type=int, default=30)
    p = sub.add_parser("compare"); p.add_argument("level", choices=["cell", "tissue", "ihc"]); p.add_argument("--min-n", type=int, default=8)
    p = sub.add_parser("sql"); p.add_argument("query")
    a = ap.parse_args()
    db = connect()
    {"info": cmd_info, "gene": cmd_gene, "profile": cmd_profile, "enriched": cmd_enriched,
     "compare": cmd_compare, "sql": cmd_sql}[a.cmd](db, a)


if __name__ == "__main__":
    main()
