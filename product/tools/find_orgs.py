"""Find the organisations that hold jobseekers in bulk.

WHY ORGANISATIONS AND NOT PEOPLE.

The product needs users and the obvious idea is the wrong one: scrape
jobseekers and mail them. That is spam, it is the user's own legal exposure
under PECR, and it is the exact thing this product refuses to do - the whole
differentiator is that it never writes to an address a human did not publish
for the purpose. Marketing it by breaking its own rule would not be a
compromise, it would make the claim untrue.

The alternative is gatekeepers. A council employability team, a college
careers service, a job club or an ex-forces employment charity each has
hundreds of jobseekers already on a mailing list, and spends its working day
looking for free things to hand them. One letter to one of those is worth more
than a thousand scraped addresses, and it is a letter they are glad to get.

WHAT THIS DOES, AND WHAT IT DELIBERATELY DOES NOT.

It ingests public registers - the Scottish Charity Register, the Charity
Commission extract, published lists of councils and colleges - and decides
which rows are plausibly in the business of helping unemployed people into
work. That decision is the hard part and it is all this file does.

It does NOT find email addresses. That is outreach.py's job and it uses the
same discovery the rest of this project uses: read the organisation's own
website, take a real published address or take nothing. No pattern is ever
guessed here or anywhere downstream of here.

A NOTE ON THE DOWNLOAD URLS, WHICH IS A REAL CAVEAT AND NOT A DISCLAIMER.

The sandbox this was written in has no general web egress - every request to
oscr.org.uk, the Charity Commission and gov.uk was refused by the gateway - so
the register URLs below could not be fetched, and their exact column headings
could not be confirmed. Two consequences, both handled rather than hoped away:

  - Columns are matched by a set of accepted aliases, not by one exact name,
    and a source whose headings match none of them raises rather than
    silently producing zero organisations. A scraper that quietly finds
    nothing looks identical to a register with nothing in it.
  - SOURCES is configuration, not fact. Confirm each URL on the first real
    run. It is intended to run from GitHub Actions, where the network works,
    the same place the rest of this project's fetching happens.

    python -m tools.find_orgs --from-file oscr.csv --dry-run
    python -m tools.find_orgs --source oscr --out data/orgs.json
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import os
import re
import sys
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
PRODUCT = os.path.dirname(HERE)

# Configuration, not fact - see the note above. Each entry is the page a
# human should check first and the file the machine should pull.
SOURCES = {
    "oscr": {
        "about": "https://www.oscr.org.uk/about-charities/search-the-register/"
                 "charity-register-download/",
        "url": os.environ.get("OSCR_REGISTER_URL", ""),
        "format": "csv",
    },
    "ccew": {
        "about": "https://register-of-charities.charitycommission.gov.uk/"
                 "en/register/full-register-download",
        "url": os.environ.get("CCEW_REGISTER_URL", ""),
        "format": "csv",
    },
}

# Header aliases. Registers disagree about what to call the same column and
# they rename them between releases, so every field accepts several spellings
# and a source matching none of them is an error rather than an empty result.
FIELDS = {
    "name": ("charity name", "charityname", "name", "organisation name",
             "registered name", "charity_name"),
    "website": ("website", "web address", "url", "charity_company_website",
                "charity_contact_web", "web"),
    "postcode": ("postcode", "post code", "charity_postcode", "postal code",
                 "charity_contact_postcode"),
    "email": ("email", "charity_contact_email", "contact email"),
    "status": ("charity_registration_status", "registration status",
               "status"),
    "purpose": ("objectives", "activities", "charitable purposes", "purposes",
                "charity_activities", "objects",
                # Northern Ireland's register describes a charity this way.
                "what the charity does"),
}

# What the organisation has to be about. Two lists rather than one score,
# because "employment" appearing anywhere is far too loose - an employment
# LAW charity and a youth employability service are not the same target.
WANTED = (
    "employability", "employment support", "back to work", "into work",
    "job club", "jobclub", "careers service", "careers guidance",
    "careers advice", "job search", "jobseeker", "job seeker",
    "unemployed", "unemployment", "out of work", "worklessness",
    "training and employment", "skills and employment", "work experience",
    "cv writing", "interview skills", "apprenticeship",
    "employment advice", "return to work", "labour market",
)

# Any one of these is enough on its own: it says getting people into work
# is the job. The rest of WANTED counts only in pairs, because one passing
# mention of "work experience" or "apprenticeship" in a long list of
# activities is a farm charity or a benevolent fund, not an employability
# service. The first run on the full register matched 1,225 with any single
# word, including exactly those.
STRONG = (
    "employability", "employment support", "back to work", "into work",
    "into employment", "job club", "jobclub", "job search", "jobseeker",
    "job seeker", "unemployed", "unemployment", "worklessness",
    "employment advice", "careers service", "careers guidance",
)

# Present in the objectives and the row is out, whatever else it says. These
# are organisations whose people are not looking for a job this week, or whose
# "employment" is somebody else's.
UNWANTED = (
    "benevolent", "almshouse", "relief in need", "pensioner",
    "employment law", "employment tribunal", "employment rights",
    "sheltered employment", "employer's liability",
    "animal", "church building", "cathedral", "village hall",
    # Scotland's register names its halls this way (first run, 29 November).
    "community hall", "memorial hall", "public hall", "church hall",
    "scout group", "guide group", "sports club", "football club",
    "grave", "cemetery", "allotment",
)

# Nothing to write to and nothing to read. A row with no website cannot have
# an address found for it, so it is not a target no matter how good it sounds.
# A label may not start or end with a hyphen: "www.-the-trust.org.uk", from
# Scotland's register, is not an address anyone can open.
_URL = re.compile(r"^(https?://)?([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,}(/|$)", re.I)


class SourceError(Exception):
    """The register did not look like the register."""


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", " ", (text or "").lower())


def pick_columns(headers) -> dict:
    """Map our field names onto this file's actual headings.

    Raises rather than returning a partial map. Half a mapping produces rows
    with no name or no website, which the filter then discards, which looks
    exactly like a register containing nothing relevant.
    """
    lowered = {(h or "").strip().lower(): h for h in headers}
    found = {}
    for field, aliases in FIELDS.items():
        for alias in aliases:
            if alias in lowered:
                found[field] = lowered[alias]
                break
    for required in ("name", "website"):
        if required not in found:
            raise SourceError(
                f"no column for {required!r} in {sorted(lowered)!r}. "
                "The register has probably renamed it; add the new spelling "
                "to FIELDS rather than loosening the check.")
    return found


def tidy_website(value: str) -> str:
    value = (value or "").strip()
    if not value or not _URL.match(value):
        return ""
    if not value.lower().startswith("http"):
        value = "https://" + value
    return value.rstrip("/")


def serves_jobseekers(purpose: str, name: str = "") -> bool:
    """Is this organisation plausibly in the business of getting people work.

    Deliberately conservative. A false positive costs a real letter to a
    charity that never asked for one, and their time belongs to the people
    they exist for. A false negative costs nothing but a name on a list.
    """
    text = _norm(f"{name} {purpose}")
    if any(bad in text for bad in UNWANTED):
        return False
    if any(strong in text for strong in STRONG):
        return True
    return sum(1 for good in WANTED if good in text) >= 2


def rows_from_csv(text: str):
    """Comma or tab separated. The Charity Commission's extract is tabs."""
    # Some charities' activity text runs past the csv module's 128KB default
    # field size, which stopped the first real run on the full register.
    csv.field_size_limit(sys.maxsize)
    first = text.split("\n", 1)[0]
    delimiter = "\t" if first.count("\t") > first.count(",") else ","
    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
    if not reader.fieldnames:
        raise SourceError("the file has no header row")
    cols = pick_columns(reader.fieldnames)
    for row in reader:
        yield {field: (row.get(column) or "").strip()
               for field, column in cols.items()}


def select(rows, limit: int | None = None) -> list[dict]:
    """The organisations worth writing to, deduplicated by website.

    Deduplicated by site rather than by name because the registers carry the
    same body under several registrations, and two letters to one inbox is
    the failure mode this whole approach is supposed to avoid.
    """
    seen, out = set(), []
    for row in rows:
        status = (row.get("status") or "").strip().lower()
        if status and status != "registered":
            continue                    # removed from the register
        site = tidy_website(row.get("website", ""))
        if not site:
            continue
        if not serves_jobseekers(row.get("purpose", ""), row.get("name", "")):
            continue
        key = re.sub(r"^www\.", "", site.split("//", 1)[-1].split("/", 1)[0].lower())
        if key in seen:
            continue
        seen.add(key)
        out.append({"name": row.get("name", "").strip(),
                    "website": site,
                    "postcode": row.get("postcode", "").strip(),
                    "email": row.get("email", "").strip()})
        if limit and len(out) >= limit:
            break
    return out


# ----------------------------------------------------------------------
# Careers services and council employment teams.
#
# These are not on the charity register, so they come from public lists of
# their own: universities and councils from Wikidata (each with its official
# website), and England's further-education and sixth-form colleges from the
# Department for Education's register of establishments (Get Information
# About Schools), which the workflow downloads. Every organisation on these
# lists is in the business of getting people into work by definition, so
# there is no filter on purpose; the filter is on the inbox (outreach.py).
# ----------------------------------------------------------------------
WIKIDATA_SPARQL = "https://query.wikidata.org/sparql"
WIKI_UA = "recruited/1.0 (https://recruited.org.uk; outreach list)"

# A university, or an instance of a kind of university (public, research,
# collegiate...). One step down the class tree, not all of them: following
# every subclass of "higher education institution" took Wikidata past its
# time limit on the first run (16 October).
UNIVERSITIES = """
SELECT DISTINCT ?org ?orgLabel ?site WHERE {
  ?org wdt:P31/wdt:P279? wd:Q3918 ;
       wdt:P17 wd:Q145 ;
       wdt:P856 ?site .
  FILTER NOT EXISTS { ?org wdt:P576 ?gone }
  FILTER(CONTAINS(LCASE(STR(?site)), ".ac.uk"))
  SERVICE wikibase:label { bd:serviceParam wikibase:language "en-gb,en". }
}
"""

# Councils by their statistics code (GSS): unitary, district, metropolitan
# and London borough in England, Welsh principal areas, Scottish council
# areas, Northern Irish districts. The website is the council's own, from the
# council or from the area it governs. A code with an end date belongs to a
# council that has gone (Caradon, Congleton and Carrick were on the first
# list, abolished in 2009).
COUNCILS = """
SELECT DISTINCT ?area ?areaLabel ?bodyLabel ?site WHERE {
  ?area p:P836 ?code .
  ?code ps:P836 ?gss .
  FILTER(REGEX(?gss, "^(E06|E07|E08|E09|W06|S12|N09)"))
  FILTER NOT EXISTS { ?code pq:P582 ?ended }
  FILTER NOT EXISTS { ?area wdt:P576 ?gone }
  OPTIONAL { ?area wdt:P194 ?body . OPTIONAL { ?body wdt:P856 ?bodySite } }
  OPTIONAL { ?area wdt:P856 ?areaSite }
  BIND(COALESCE(?bodySite, ?areaSite) AS ?site)
  FILTER(BOUND(?site))
  SERVICE wikibase:label { bd:serviceParam wikibase:language "en-gb,en". }
}
"""

LISTS = {
    "universities": {"query": UNIVERSITIES, "kind": "careers",
                     "hosts": (".ac.uk",)},
    "councils": {"query": COUNCILS, "kind": "council",
                 "hosts": (".gov.uk", ".gov.wales", ".gov.scot")},
}

# One institution, many sites: physics.ox.ac.uk and www.ox.ac.uk are one
# university and one careers service. Under these suffixes the name that
# matters is the label just before the suffix.
_SHARED_SUFFIX = (".ac.uk", ".gov.uk", ".gov.wales", ".gov.scot", ".sch.uk")


def institution(host: str) -> str:
    host = (host or "").lower().removeprefix("www.")
    for suffix in _SHARED_SUFFIX:
        if host.endswith(suffix):
            label = host[:-len(suffix)].rsplit(".", 1)[-1]
            return label + suffix
    return host


def _host_of(site: str) -> str:
    return site.split("//", 1)[-1].split("/", 1)[0].lower().removeprefix("www.")


def wikidata_rows(query: str, opener=urllib.request.urlopen, *,
                  tries: int = 3, pause: float = 20) -> list[dict]:
    """Rows from Wikidata's query service. It answers 5xx when busy, so a
    failure is tried again after a pause before the list is given up."""
    import time
    import urllib.error
    from urllib.parse import urlencode
    url = WIKIDATA_SPARQL + "?" + urlencode({"query": query, "format": "json"})
    req = urllib.request.Request(url, headers={
        "User-Agent": WIKI_UA, "Accept": "application/sparql-results+json"})
    for attempt in range(tries):
        try:
            with opener(req, timeout=120) as response:
                data = json.loads(response.read().decode("utf-8", "replace"))
            break
        except urllib.error.HTTPError as exc:
            if exc.code < 500 or attempt == tries - 1:
                raise
        except (urllib.error.URLError, TimeoutError):
            if attempt == tries - 1:
                raise
        if pause:
            time.sleep(pause)
    rows = []
    for b in data.get("results", {}).get("bindings", []):
        def v(name):
            return (b.get(name) or {}).get("value", "")
        name = v("bodyLabel") or v("orgLabel") or v("areaLabel")
        if re.fullmatch(r"Q\d+", name or ""):
            name = ""               # no English label
        # Wikidata calls some councils "council of Adur District Council".
        name = re.sub(r"^council of (?=.*\bcouncil\b)", "", name, flags=re.I)
        rows.append({"name": name, "website": v("site")})
    return rows


def listed(rows, kind: str, hosts: tuple, limit: int | None = None) -> list[dict]:
    """A public list's rows as organisations to write to: the official site
    on the expected kind of address, one per institution, the institution's
    main site in preference to one of its departments'."""
    best: dict[str, dict] = {}
    for row in rows:
        site = tidy_website(row.get("website", ""))
        name = (row.get("name") or "").strip()
        if not site or not name:
            continue
        host = _host_of(site)
        if not host.endswith(hosts):
            continue
        key = institution(host)
        org = {"name": name, "website": site, "postcode": "", "email": "",
               "kind": kind}
        have = best.get(key)
        if have is None or (_host_of(have["website"]) != key and host == key):
            best[key] = org
    out = sorted(best.values(), key=lambda o: o["name"].lower())
    return out[:limit] if limit else out


# Get Information About Schools: the colleges, open, with a website.
COLLEGE_TYPES = ("further education", "sixth form centres")
GIAS_FIELDS = {
    "name": "establishmentname",
    "website": "schoolwebsite",
    "status": "establishmentstatus (name)",
    "type": "typeofestablishment (name)",
    "postcode": "postcode",
}


def colleges(text: str, limit: int | None = None) -> list[dict]:
    csv.field_size_limit(sys.maxsize)
    reader = csv.DictReader(io.StringIO(text))
    lowered = {(h or "").strip().lower(): h for h in reader.fieldnames or []}
    missing = [f for f in ("name", "website", "type")
               if GIAS_FIELDS[f] not in lowered]
    if missing:
        raise SourceError(f"no column for {missing!r}: the schools register "
                          "has probably renamed it")
    col = {f: lowered.get(c) for f, c in GIAS_FIELDS.items()}
    rows = []
    for row in reader:
        kind = (row.get(col["type"]) or "").strip().lower()
        status = (row.get(col["status"]) or "open").strip().lower() \
            if col["status"] else "open"
        if kind not in COLLEGE_TYPES or not status.startswith("open"):
            continue
        rows.append({"name": row.get(col["name"]) or "",
                     "website": row.get(col["website"]) or ""})
    return listed(rows, "careers", (".ac.uk", ".uk", ".com", ".org"), limit)


# Where each devolved register links its current file from. The files carry
# their date in the name and move, so a run looks the link up each time
# instead of keeping one. (The first guess at fixed addresses, on 29
# November, answered 404 for both.) Northern Ireland's is on the Open Data NI
# portal, whose API lists a dataset's files; Scotland's is linked from the
# Scottish Charity Regulator's download page.
DISCOVER = {
    "oscr": (
        "https://www.oscr.org.uk/about-charities/search-the-register/"
        "download-the-scottish-charity-register/",
        "https://www.oscr.org.uk/about-charities/search-the-register/"
        "charity-register-download/",
    ),
    "ccni": (
        "https://www.opendatani.gov.uk/api/3/action/package_search"
        "?q=register+of+charities&rows=20",
        "https://admin.opendatani.gov.uk/api/3/action/package_search"
        "?q=register+of+charities&rows=20",
    ),
}

# The link that is the register itself, where a page names its files by
# path rather than by extension. OSCR's page (29 November 2026) offers
# /download/charity-register beside the top-300, five-year and former
# registers; only the first is the current register.
PREFERRED = {
    "oscr": re.compile(r"/download/charity-register/?$", re.I),
}

_DATA_LINK = re.compile(
    r"""href\s*=\s*["']([^"']+?\.(?:zip|csv)(?:\?[^"']*)?)["']""", re.I)
# Anything else on a download page that might be the file: a link or a form
# that says download, export or csv. Reported when no file link is found,
# so the next person can see what the page offers instead of guessing.
_MAYBE = re.compile(
    r"""(?:href|action)\s*=\s*["']([^"']*(?:download|export|csv|zip)[^"']*)["']""",
    re.I)


def _csv_resource(resources) -> str:
    for res in resources or []:
        url = (res.get("url") or "").strip()
        kind = (res.get("format") or "").lower()
        label = f"{res.get('name') or ''} {url}".lower()
        if url and (kind == "csv" or url.lower().endswith(".csv")) \
                and "removed" not in label:
            return url
    return ""


def discover(source: str, opener=urllib.request.urlopen) -> str:
    """The current download link for a register, read from the page or API
    that publishes it. Raises SourceError, saying what was tried and what
    each page offered, when none is found - a run that silently had no
    Scottish charities would look like a register with none in it."""
    import html
    from urllib.parse import urljoin

    tried = []
    for page in DISCOVER.get(source, ()):
        try:
            request = urllib.request.Request(page, headers={"User-Agent": WIKI_UA})
            with opener(request, timeout=120) as response:
                text = response.read().decode("utf-8", "replace")
        except Exception as exc:  # noqa: BLE001 - a 404 or a refused host
            tried.append(f"{page}: {exc}")
            continue
        if "/api/3/action/" in page:
            try:
                result = json.loads(text)["result"]
            except (ValueError, KeyError, TypeError):
                tried.append(f"{page}: not an answer from the data portal")
                continue
            # package_show answers with one dataset, package_search a list.
            datasets = result.get("results") if isinstance(result, dict) \
                and "results" in result else [result]
            datasets = sorted(datasets or [], key=lambda d: (
                "register of charities" not in (d.get("title") or "").lower()))
            for dataset in datasets:
                url = _csv_resource((dataset or {}).get("resources"))
                if url:
                    return url
            names = [d.get("title") or d.get("name") for d in datasets][:8]
            tried.append(f"{page}: no CSV file listed (datasets: {names})")
            continue
        offered = sorted({html.unescape(m.group(1)) for m in _MAYBE.finditer(text)})
        wanted = PREFERRED.get(source)
        for link in offered:
            if wanted and wanted.search(link.split("?", 1)[0]):
                return urljoin(page, link)
        for match in _DATA_LINK.finditer(text):
            return urljoin(page, html.unescape(match.group(1)))
        offered = offered[:10]
        tried.append(f"{page}: no link to a .zip or .csv (it offers: {offered})")
    raise SourceError(f"no download link found for {source!r}: "
                      + "; ".join(tried or ["no pages known"]))


def fetch(url: str, opener=urllib.request.urlopen) -> str:
    if not url:
        raise SourceError(
            "no URL configured for this source. Set the environment variable "
            "named in SOURCES, or pass --from-file. The register addresses "
            "could not be confirmed from the sandbox this was written in.")
    with opener(url, timeout=120) as response:
        return response.read().decode("utf-8", "replace")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--source", choices=sorted(SOURCES) + sorted(LISTS))
    ap.add_argument("--from-file", help="a register already downloaded")
    ap.add_argument("--colleges", action="store_true",
                    help="--from-file is the schools register (Get "
                         "Information About Schools): take its colleges")
    ap.add_argument("--out", default=os.path.join(PRODUCT, "data", "orgs.json"))
    ap.add_argument("--limit", type=int)
    ap.add_argument("--dry-run", action="store_true",
                    help="print what would be written, write nothing")
    ap.add_argument("--discover", choices=sorted(DISCOVER),
                    help="print the register's current download link and stop")
    args = ap.parse_args(argv)

    if args.discover:
        print(discover(args.discover))
        return 0

    if args.source in LISTS:
        spec = LISTS[args.source]
        orgs = listed(wikidata_rows(spec["query"]), spec["kind"],
                      spec["hosts"], limit=args.limit)
    elif args.from_file and args.colleges:
        # The register is published in Windows-1252, not UTF-8.
        text = open(args.from_file, encoding="cp1252", errors="replace").read()
        orgs = colleges(text, limit=args.limit)
    elif args.from_file:
        text = open(args.from_file, encoding="utf-8", errors="replace").read()
        orgs = select(rows_from_csv(text), limit=args.limit)
    elif args.source:
        text = fetch(SOURCES[args.source]["url"])
        orgs = select(rows_from_csv(text), limit=args.limit)
    else:
        ap.error("give --source or --from-file")

    print(f"{len(orgs)} organisations")
    for org in orgs[:10]:
        print(f"  {org['name']}  {org['website']}")
    if len(orgs) > 10:
        print(f"  ... and {len(orgs) - 10} more")

    if args.dry_run:
        print("\n--dry-run: nothing written")
        return 0

    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(orgs, f, indent=1, ensure_ascii=False)
    print(f"\nwritten to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
