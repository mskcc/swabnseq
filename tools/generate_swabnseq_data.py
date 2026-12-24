#!/usr/bin/env python3
"""Turn a Qiime level-7 taxonomy CSV into the two files the app serves.

    python3 tools/generate_swabnseq_data.py result_level-7.csv --year 2026 --expect-samples 200

Writes swab_n_seq_results.py and download.py next to the CSV, then checks them.

This is the routine from Confluence page 98874377 with two corrections:

  * the summary row was sized by a hardcoded 1268; it is now sized from the
    header count, so a year with more taxa cannot raise an IndexError.
    (2025 had 823 headers, so the literal happened to be big enough.)

  * the organism lookup used org_splition[ind - 1]. That is off by one:
    org_splition is built from headers[1:], and ind already starts at 0 for
    the first count column. Re-running both variants against the 2025 input
    (download.py) and output (swab_n_seq_results.py) in this repo: ind - 1
    reproduced 0 of 162 samples, ind reproduced all 162. The published page
    is wrong; the data was generated with ind.

The sample keys are the row order of the CSV. The app looks a card number up
directly as data['results'][n] with no offset, and the file keeps no sample
names, so if the CSV is not in card order every card shows the wrong swab and
nothing downstream can detect it. --expect-samples is a guard, not a fix.
"""

import argparse
import json
import os
import sys

try:
    import pandas as pd
except ImportError:
    sys.exit("pandas is required: pip install pandas")


def _parse_org(header):
    """'k__Bacteria;p__Firmicutes;...' -> {'k': 'Bacteria', 'p': ...}"""
    org = {}
    for part in header.split(';'):
        bits = part.split('__')
        if len(bits) == 2 and bits[0] != "" and bits[1] != "":
            org[bits[0]] = bits[1]
    # A species name is the binomial, Genus + epithet: the organism is
    # "Propionibacterium acnes", not "acnes". Qiime gives the two ranks
    # separately, and the summary groups by the species value alone, so
    # a bare epithet both mislabels the chart and merges distinct
    # organisms - 2026 has 16 epithets shared by more than one genus,
    # e.g. kroppenstedtii under both Corynebacterium and Gordonia.
    # Greengenes sometimes already carries the genus in the species
    # field ("Wolbachia endosymbiont of ..."); prefixing would double it.
    if org.get('s') and org.get('g') and not org['s'].startswith(org['g']):
        org['s'] = org['g'] + ' ' + org['s']
    return org


def split_orgs(headers):
    return [_parse_org(h) for h in headers[1:]]


def build(csv_path):
    frame = pd.read_csv(csv_path)
    raw = frame.to_dict('split')

    # The barplot export carries columns that are not taxonomies: an
    # "Unassigned;__;__..." column and the metadata columns copied from
    # sample_metadata.tsv (BarcodeSequence, LinkerPrimerSequence,
    # Description). Summing text as counts would fail, and an empty org
    # would become a nameless organism, so drop anything that does not
    # parse into at least one rank. 2025's CSV had none of these, so this
    # is a no-op there.
    cols = raw['columns']
    keep = [0] + [i for i in range(1, len(cols)) if _parse_org(cols[i])]
    dropped = [cols[i] for i in range(1, len(cols)) if i not in keep]
    if dropped:
        print("  ignoring %d non-taxonomy column(s): %s"
              % (len(dropped), ", ".join(d[:40] for d in dropped)))
    def _whole(v):
        # pandas infers float64 for this year's CSV, which would write
        # "count": 19880.0 where every previous year wrote 19880 - visible
        # in the /download export. Keep whole numbers as ints.
        if isinstance(v, float) and v.is_integer():
            return int(v)
        return v

    raw = {'columns': [cols[i] for i in keep],
           'data': [[_whole(row[i]) for i in keep] for row in raw['data']]}

    headers = raw['columns']
    download = {
        'headers': headers,
        'data': {str(i + 1): row for i, row in enumerate(raw['data'])},
        # sized from the headers, not a literal
        'summary': ['summary'] + [0] * (len(headers) - 1),
    }
    for col in range(1, len(headers)):
        for row in raw['data']:
            download['summary'][col] += row[col]

    orgs = split_orgs(headers)
    results = {}
    for key, row in download['data'].items():
        entries = []
        for ind, count in enumerate(row[1:]):
            if count != 0:
                entries.append({'count': count, 'org': orgs[ind]})  # ind, not ind - 1
        results[key] = entries

    ranks = {r: {} for r in ('c', 'g', 'f', 'k', 'o', 'p', 's')}
    for entries in results.values():
        for entry in entries:
            for rank, name in entry['org'].items():
                ranks[rank][name] = ranks[rank].get(name, 0) + entry['count']

    summary = {}
    for rank, counts in ranks.items():
        if counts:
            summary[rank] = [{'count': c, 'org': {rank: n}} for n, c in counts.items()]

    return download, {'results': results, 'summary': summary}


def check(parsed, expect_samples):
    results = parsed['results']
    problems, notes = [], []

    ids = sorted(int(k) for k in results)
    notes.append("samples: %d" % len(ids))
    if ids != list(range(1, len(ids) + 1)):
        problems.append("sample keys are not contiguous from 1 - card numbers will not line up")
    if expect_samples and len(ids) != expect_samples:
        problems.append("expected %d samples, got %d" % (expect_samples, len(ids)))

    empty = [k for k, v in results.items() if not v]
    thin = [k for k, v in results.items() if 0 < len(v) <= 2]
    if empty:
        problems.append("empty samples (dead card numbers): %s" % ", ".join(sorted(empty, key=int)))
    if thin:
        notes.append("very thin samples (check against RunQC): %s" % ", ".join(sorted(thin, key=int)))

    sizes = sorted(len(v) for v in results.values())
    if sizes:
        notes.append("organisms per sample: min %d, median %d, max %d (2025: 7 / 49 / 238)"
                     % (sizes[0], sizes[len(sizes) // 2], sizes[-1]))

    total = sum(len(v) for v in results.values())
    species = sum(1 for v in results.values() for e in v if 's' in e['org'])
    if total:
        pct = 100.0 * species / total
        notes.append("entries reaching species: %d of %d (%.1f%%) - 2025 was 13.3%%" % (species, total, pct))
        if not 5 <= pct <= 25:
            problems.append("species share %.1f%% is far from 2025's 13.3%% - check the classifier step" % pct)

    notes.append("summary ranks: %s" % {r: len(v) for r, v in sorted(parsed['summary'].items())})
    return problems, notes


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('csv', help="result_level-7.csv exported from taxa-bar-plots.qzv at level 7")
    ap.add_argument('--year', required=True, help="e.g. 2026 - only used in messages")
    ap.add_argument('--expect-samples', type=int, default=None, help="e.g. 200")
    ap.add_argument('--outdir', default=None, help="defaults to the CSV's directory")
    args = ap.parse_args()

    outdir = args.outdir or os.path.dirname(os.path.abspath(args.csv))
    download, parsed = build(args.csv)

    problems, notes = check(parsed, args.expect_samples)
    for note in notes:
        print("  " + note)

    if problems:
        print("\nPROBLEMS:")
        for p in problems:
            print("  - " + p)
        print("\nNothing written. Fix the input, or re-run once the problems are understood.")
        return 1

    for name, payload in (('download.py', download), ('swab_n_seq_results.py', parsed)):
        path = os.path.join(outdir, name)
        with open(path, 'w') as handle:
            handle.write('data = ' + json.dumps(payload, indent=6))
        print("  wrote %s (%.1f MB)" % (path, os.path.getsize(path) / 1e6))

    print("\nChecks passed for %s. Still verify by hand:" % args.year)
    print("  - the CSV was in card order (nothing here can tell)")
    print("  - one sample's top organism matches the Qiime barplot")
    return 0


if __name__ == '__main__':
    sys.exit(main())
