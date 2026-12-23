"""Benchmark v2 dataset changes (run once; safe to re-run - it never duplicates rows).

1. Two new segments, as in the Openbenchmarks benchmark:
   subsidiary (B001-B040)  the company's own website; a provider should describe the company itself,
                            not its parent (parent names/domains are stored to detect that automatically)
   rebrand    (N001-N040)  companies that changed name (and often domain) between 2017 and 2026; the
                            current domain is sent, and the old name is stored to detect stale records
2. Hand-check sample raised from 10 to 15 companies per segment (7 segments = 105 companies).
   The 50 companies already checked stay in; 5 more per old segment are added at random (fixed seed).

Sources: company press releases / annual reports / news coverage of each change (see the notes column).
"""
from __future__ import annotations

import csv
import random
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "data" / "domains.csv"
HAND_CHECK_PER_SEGMENT = 15
SEED = 2026

# domain, company, country, parent names (;), parent domains (;)
SUBSIDIARIES = [
    ("youtube.com", "YouTube", "United States", "Google;Alphabet", "google.com;abc.xyz"),
    ("instagram.com", "Instagram", "United States", "Meta;Meta Platforms;Facebook", "meta.com;facebook.com"),
    ("whatsapp.com", "WhatsApp", "United States", "Meta;Meta Platforms;Facebook", "meta.com;facebook.com"),
    ("linkedin.com", "LinkedIn", "United States", "Microsoft", "microsoft.com"),
    ("github.com", "GitHub", "United States", "Microsoft", "microsoft.com"),
    ("zappos.com", "Zappos", "United States", "Amazon", "amazon.com"),
    ("wholefoodsmarket.com", "Whole Foods Market", "United States", "Amazon", "amazon.com"),
    ("twitch.tv", "Twitch", "United States", "Amazon", "amazon.com"),
    ("audible.com", "Audible", "United States", "Amazon", "amazon.com"),
    ("imdb.com", "IMDb", "United States", "Amazon", "amazon.com"),
    ("ring.com", "Ring", "United States", "Amazon", "amazon.com"),
    ("waymo.com", "Waymo", "United States", "Alphabet;Google", "abc.xyz;google.com"),
    ("mojang.com", "Mojang Studios", "Sweden", "Microsoft", "microsoft.com"),
    ("slack.com", "Slack", "United States", "Salesforce", "salesforce.com"),
    ("tableau.com", "Tableau", "United States", "Salesforce", "salesforce.com"),
    ("heroku.com", "Heroku", "United States", "Salesforce", "salesforce.com"),
    ("pixar.com", "Pixar", "United States", "Disney;The Walt Disney Company", "disney.com;thewaltdisneycompany.com"),
    ("lucasfilm.com", "Lucasfilm", "United States", "Disney;The Walt Disney Company", "disney.com;thewaltdisneycompany.com"),
    ("espn.com", "ESPN", "United States", "Disney;The Walt Disney Company", "disney.com;thewaltdisneycompany.com"),
    ("marvel.com", "Marvel Entertainment", "United States", "Disney;The Walt Disney Company", "disney.com;thewaltdisneycompany.com"),
    ("skoda-auto.com", "Skoda Auto", "Czechia", "Volkswagen;Volkswagen Group;Volkswagen AG", "volkswagen-group.com;volkswagen.com;vw.com"),
    ("audi.com", "Audi", "Germany", "Volkswagen;Volkswagen Group;Volkswagen AG", "volkswagen-group.com;volkswagen.com;vw.com"),
    ("lamborghini.com", "Automobili Lamborghini", "Italy", "Audi;Volkswagen;Volkswagen Group", "audi.com;volkswagen-group.com"),
    ("bentleymotors.com", "Bentley Motors", "United Kingdom", "Volkswagen;Volkswagen Group", "volkswagen-group.com"),
    ("opel.com", "Opel", "Germany", "Stellantis", "stellantis.com"),
    ("volvocars.com", "Volvo Cars", "Sweden", "Geely;Zhejiang Geely Holding Group", "geely.com;zgh.com"),
    ("jaguarlandrover.com", "Jaguar Land Rover", "United Kingdom", "Tata Motors;Tata", "tatamotors.com;tata.com"),
    ("timhortons.com", "Tim Hortons", "Canada", "Restaurant Brands International", "rbi.com"),
    ("popeyes.com", "Popeyes", "United States", "Restaurant Brands International", "rbi.com"),
    ("geico.com", "GEICO", "United States", "Berkshire Hathaway", "berkshirehathaway.com"),
    ("duracell.com", "Duracell", "United States", "Berkshire Hathaway", "berkshirehathaway.com"),
    ("converse.com", "Converse", "United States", "Nike", "nike.com"),
    ("sephora.com", "Sephora", "France", "LVMH", "lvmh.com"),
    ("tiffany.com", "Tiffany & Co.", "United States", "LVMH", "lvmh.com"),
    ("swiss.com", "Swiss International Air Lines", "Switzerland", "Lufthansa;Lufthansa Group;Deutsche Lufthansa", "lufthansagroup.com;lufthansa.com"),
    ("austrian.com", "Austrian Airlines", "Austria", "Lufthansa;Lufthansa Group;Deutsche Lufthansa", "lufthansagroup.com;lufthansa.com"),
    ("eurowings.com", "Eurowings", "Germany", "Lufthansa;Lufthansa Group;Deutsche Lufthansa", "lufthansagroup.com;lufthansa.com"),
    ("ajet.com", "AJet", "Turkey", "Turkish Airlines;Turk Hava Yollari", "turkishairlines.com;thy.com"),
    ("yapikredi.com.tr", "Yapi Kredi", "Turkey", "Koc Holding;Koc", "koc.com.tr"),
    ("migros.com.tr", "Migros", "Turkey", "Anadolu Group;AG Anadolu Grubu", "anadolugrubu.com.tr"),
]

# current domain, current name(s), country, old name(s), old domain(s), year of the change
REBRANDS = [
    ("x.com", "X;X Corp", "United States", "Twitter", "twitter.com", 2023),
    ("block.xyz", "Block", "United States", "Square", "squareup.com", 2021),
    ("zoom.com", "Zoom Communications;Zoom", "United States", "Zoom Video Communications", "zoom.us", 2024),
    ("surveymonkey.com", "SurveyMonkey", "United States", "Momentive;Momentive Global", "momentive.ai", 2023),
    ("brevo.com", "Brevo", "France", "Sendinblue", "sendinblue.com", 2023),
    ("kellanova.com", "Kellanova", "United States", "Kellogg Company;Kellogg's;Kellogg", "kelloggcompany.com", 2023),
    ("rtx.com", "RTX", "United States", "Raytheon Technologies", "", 2023),
    ("wise.com", "Wise", "United Kingdom", "TransferWise", "transferwise.com", 2021),
    ("vercel.com", "Vercel", "United States", "ZEIT", "zeit.co", 2020),
    ("miro.com", "Miro", "United States", "RealtimeBoard", "realtimeboard.com", 2019),
    ("getdbt.com", "dbt Labs", "United States", "Fishtown Analytics", "fishtownanalytics.com", 2021),
    ("shortcut.com", "Shortcut", "United States", "Clubhouse;Clubhouse Software", "clubhouse.io", 2021),
    ("kit.com", "Kit", "United States", "ConvertKit", "convertkit.com", 2024),
    ("bird.com", "Bird", "Netherlands", "MessageBird", "messagebird.com", 2024),
    ("37signals.com", "37signals", "United States", "Basecamp", "basecamp.com", 2022),
    ("planful.com", "Planful", "United States", "Host Analytics", "hostanalytics.com", 2019),
    ("wunderkind.co", "Wunderkind", "United States", "BounceX;Bounce Exchange", "bouncex.com", 2020),
    ("eternal.com", "Eternal", "India", "Zomato", "zomato.com", 2025),
    ("qnb.com.tr", "QNB;QNB Bank", "Turkey", "QNB Finansbank;Finansbank", "qnbfinansbank.com", 2024),
    ("garantibbva.com.tr", "Garanti BBVA", "Turkey", "Garanti Bankasi;Garanti Bank", "garanti.com.tr", 2019),
    ("yahooinc.com", "Yahoo", "United States", "Verizon Media;Oath", "verizonmedia.com", 2021),
    ("ro.co", "Ro", "United States", "Roman;Roman Health", "getroman.com", 2020),
    ("make.com", "Make", "Czechia", "Integromat", "integromat.com", 2022),
    ("jacobs.com", "Jacobs;Jacobs Solutions", "United States", "Jacobs Engineering Group;Jacobs Engineering", "", 2022),
    ("reckitt.com", "Reckitt", "United Kingdom", "Reckitt Benckiser;Reckitt Benckiser Group", "rb.com", 2021),
    ("natwestgroup.com", "NatWest Group;NatWest", "United Kingdom", "Royal Bank of Scotland Group;RBS", "rbs.com", 2020),
    ("thecignagroup.com", "The Cigna Group;Cigna Group", "United States", "Cigna Corporation", "cigna.com", 2023),
    ("elevancehealth.com", "Elevance Health", "United States", "Anthem;Anthem Inc", "antheminc.com", 2022),
    ("lumen.com", "Lumen Technologies;Lumen", "United States", "CenturyLink", "centurylink.com", 2020),
    ("neuehealth.com", "NeueHealth", "United States", "Bright Health;Bright Health Group", "brighthealthcare.com", 2023),
    ("learneo.com", "Learneo", "United States", "Course Hero", "coursehero.com", 2022),
    ("proton.me", "Proton;Proton AG", "Switzerland", "ProtonMail;Proton Technologies", "protonmail.com", 2022),
    ("tuta.com", "Tuta", "Germany", "Tutanota", "tutanota.com", 2023),
    ("strategy.com", "Strategy", "United States", "MicroStrategy", "microstrategy.com", 2025),
    ("franklintempleton.com", "Franklin Templeton", "United States", "Franklin Resources", "", 2026),
    ("gendigital.com", "Gen Digital;Gen", "United States", "NortonLifeLock;Symantec", "nortonlifelock.com", 2022),
    ("equinor.com", "Equinor", "Norway", "Statoil", "statoil.com", 2018),
    ("orsted.com", "Orsted", "Denmark", "DONG Energy", "dongenergy.com", 2017),
    ("bookingholdings.com", "Booking Holdings", "United States", "The Priceline Group;Priceline Group", "pricelinegroup.com", 2018),
    ("sea.com", "Sea Limited;Sea", "Singapore", "Garena", "", 2017),
]

NEW_COLUMNS = ["parent_names", "parent_domains", "old_names", "old_domains", "change_year"]


def main() -> None:
    with open(DATASET, encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        cols = list(reader.fieldnames)
        rows = list(reader)
    for c in NEW_COLUMNS:
        if c not in cols:
            cols.append(c)
    have = {r["clean_domain"] for r in rows}
    ids = {r["row_id"] for r in rows}
    added = 0
    for i, (dom, name, country, pnames, pdoms) in enumerate(SUBSIDIARIES, 1):
        rid = f"B{i:03d}"
        if rid in ids or dom in have:
            continue
        rows.append({"row_id": rid, "segment": "subsidiary", "company_name": name, "input_value": dom,
                     "clean_domain": dom, "country": country, "source": "curated-v2", "hand_check": "0",
                     "parent_names": pnames, "parent_domains": pdoms})
        added += 1
    for i, (dom, names, country, old, old_dom, year) in enumerate(REBRANDS, 1):
        rid = f"N{i:03d}"
        if rid in ids or dom in have:
            continue
        rows.append({"row_id": rid, "segment": "rebrand", "company_name": names.split(";")[0], "input_value": dom,
                     "clean_domain": dom, "country": country, "source": "curated-v2", "hand_check": "0",
                     "old_names": old, "old_domains": old_dom, "change_year": str(year),
                     "ref_status": "renamed"})
        added += 1

    # hand-check: top every segment up to HAND_CHECK_PER_SEGMENT (existing picks are kept)
    rng = random.Random(SEED)
    for seg in sorted({r["segment"] for r in rows}):
        seg_rows = [r for r in rows if r["segment"] == seg]
        picked = [r for r in seg_rows if str(r.get("hand_check")) in ("1", "True", "true")]
        pool = [r for r in seg_rows if r not in picked]
        rng.shuffle(pool)
        for r in pool[: max(0, HAND_CHECK_PER_SEGMENT - len(picked))]:
            r["hand_check"] = "1"
    for r in rows:
        r["hand_check"] = "1" if str(r.get("hand_check")) in ("1", "True", "true") else "0"
        for c in cols:
            r.setdefault(c, "")

    with open(DATASET, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)
    by_seg = {}
    for r in rows:
        s = by_seg.setdefault(r["segment"], [0, 0])
        s[0] += 1
        s[1] += r["hand_check"] == "1"
    print(f"Added {added} rows -> {len(rows)} total")
    for seg, (n, hc) in sorted(by_seg.items()):
        print(f"  {seg:<11} {n:>4} rows, {hc:>3} hand-check")


if __name__ == "__main__":
    main()
