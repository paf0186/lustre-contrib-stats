# lustre-contrib-stats

Who writes Lustre, and for whom. This counts merged patches in a
[lustre-release](https://github.com/lustre/lustre-release) clone per author over
a period, works out each author's organisation at chosen dates from their commit
email addresses, and writes an HTML report with pie charts, plus JSON and CSV.

Python 3 standard library only.

## Quick start

```sh
./run.sh ~/lustre-release          # the December 2026 report (5 years, 3 dates)
open out/report.html
```

Or choose your own period and dates:

```sh
./lustre_contrib_stats.py --repo ~/lustre-release --fetch \
    --since 2019-01-01 --until 2025-12-31 \
    --snapshot "End of 2022=2022-12-31" --snapshot "End of 2024=2024-12-31" \
    --top 30 --out out/
```

`--since` defaults to five years before `--until`, which defaults to today.
Affiliation is always reported at the start date, at each `--snapshot`, and
"most recent". `--intro FILE` puts an HTML fragment (your write-up) at the top.

## Output

| File | What it holds |
|---|---|
| `out/report.html` | Self-contained page: organisation pies at each date, people pie and table, lines-changed table, method notes |
| `out/stats.json` | Every author: patches, lines, first/last patch, emails, affiliation at each date |
| `out/top_by_patches.csv`, `out/top_by_lines.csv` | Top N tables |

The summary table is also printed to stdout.

## How affiliation is decided

- A **patch** is a non-merge commit on the ref (default `origin/master`) whose
  commit date, which for Lustre is the landing date, falls in the period. Names
  are merged with the tree's `.mailmap` plus `merge_names` in the config.
- Each commit is mapped to an organisation from the author email *as
  committed*, not the `.mailmap` address: `.mailmap` rewrites old addresses to a
  person's current one, which would erase where they worked at the time (for
  example it maps a gmail address to an Oracle one for every date). Names still
  come from `.mailmap`. The domain is looked up in `domains`
  in `affiliations.json` (Whamcloud counts as DDN; Cray and SGI as HPE).
  Personal domains (gmail, infradead.org, own domains) carry no affiliation,
  so a commit from one counts for whichever employer the person's other
  commits around that date show.
- **At a date**: the most common organisation among the person's commits
  *written* from 180 days before to 90 days after it. Patches often land months
  after they are written, so the window reaches forward. With no commits in the
  window, their last organisation before it. A person whose first patch is more
  than a year after the date is "Not yet contributing".
- **Most recent**: the most common organisation among the person's last 10
  commits, ignoring any written more than a year before their latest.
- Only personal addresses in the window gives "Independent / personal email".

Email is a proxy: it lags a job change while old patches land, and misses
people who keep one address. Fix those in `affiliations.json` under `people`.
`always` fixes every date, `ranges` fixes a period, and `now` sets only the
most recent affiliation, for someone who has moved but has no patches from the
new employer yet:

```json
"people": {
  "James Simmons": {"always": "ORNL"},
  "Someone Else": {"ranges": [{"from": "2024-01-01", "to": "2024-12-31", "org": "Oracle"}]},
  "Recent Mover": {"now": "TLC"}
}
```

**Lines changed** is lines added plus removed, leaving out bulk-imported paths
(`loc_exclude_prefixes`: kernel configs and ldiskfs kernel patches, which
otherwise dominate). The unfiltered count is in `stats.json` as `loc_raw`.

## Tests

```sh
python3 -m unittest test_lustre_contrib_stats
```
